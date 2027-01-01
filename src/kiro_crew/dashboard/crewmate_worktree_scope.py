"""Point a crewmate's worker at the crewmate's own worktree, at the start of its turn.

A worker session a crewmate opened (a ``template`` record on
``kirocrew-mate-worker`` carrying the crewmate's ``member_id``) gets its
``slot.project`` -- its cwd and project scope -- set to the crewmate's own git
worktree of the repository the turn is about (:mod:`kiro_crew.crewmate_worktree`).
The repository is read from the paths this turn's message names, then from the
slot's current project; the first one inside a git repository wins. A path in
the worktree the worker already runs in (or in that repository's own checkout)
leaves it where it is, so its session is not reset for nothing. A project a person
picked for the session (``slot._project_picked``, held on the transcript binding
and set by ``api_chat_slot_project``) is kept as it is.

Called by turn admission (``chat_turn.turn_admission``) right after the
crewmate's Profile Permissions are seeded and before the provider is claimed, so
a first turn, a restored slot and a resumed one alike start in the worktree. A
change of project on a session that already runs arms the same deferred reset
``set_project`` arms, so the next spawn takes the new cwd. Git failing leaves the
turn on its current project.

A worker whose session is closed loses the worktrees that were its own (a
repository the edition lays out per worker): :func:`release_closed_worker`,
called by ``chat_api.slot_lifecycle.close_slot`` once the close commits. The
cleanup also removes the folders the worker moved off when its Bot was rebound to
another workspace (:func:`_release_prior_roots`), and records in the transcript
that it is under way until it has run, so the next close cleanup of another
worker of the same Bot finishes one a crash cut short
(:func:`_sweep_crash_orphans`), holding that worker's own key.

The cleanup and everything that starts work in a worker's folder hold the
worker's key in turn (:func:`_holding_worker_key`), so they never interleave: the
cleanup from its admission at the close to the hand-over of the project it moved,
a worker turn from its wait to taking its project, and a start that reads the
slot's project ahead of a turn (:func:`settle_worker_project`: the eager spawn, a
thread reply, a side chat) while it reads it. Such a start keeps running after it
reads, and a close does not cancel it, so the cleanup waits for every start that
settled before it before it removes anything. One that takes the key once the
close has removed its slot is behind the cleanup, so it finds the slot closed
(:func:`is_closed_worker`) and touches nothing. The idle sweep's archive removes
nothing, so a side chat or thread reply on an archived slot goes ahead until a
cleanup of the same worker, from a later close, or a deletion of its Bot that
closed the worker has held the key (:func:`fence_deleted_bot_workers`). A turn on a
slot that left the map, closed or archived, runs where it is
(:func:`scope_worker_turn`). A worker with no folder of its own,
there or due back from an earlier close (the Bot's shared worktree, as on the
Defaults), has nothing to remove and nothing a start would make again, so its
cleanup neither waits for its starts nor makes its slot closed; a deletion of its
Bot that closes the worker does, since it removes that worktree
(:func:`fence_deleted_bot_workers`). A worker
reopened while its cleanup runs therefore waits for it and then starts on the
project it left; the next turn's lookup makes the worktree again on the worker's
branch if it was removed.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import replace
from pathlib import PurePath
from typing import Any

from kiro_crew import crewmate_worktree as cw
from kiro_crew.config import loader

logger = logging.getLogger(__name__)

#: Most project moves kept for workers whose next turn has not come yet.
_MAX_KEPT_MOVES = 256
#: The state attribute mapping each worker slot that left the slot map to its :class:`_Exit`.
_EXITS = "_worker_exits"
#: The state attribute mapping a worker key to the :class:`_Exit` its slots that left
#: the map share until a cleanup of that worker with a folder of its own, or a deletion
#: of its Bot that closed the worker, holds its key.
_OPEN_EXITS = "_worker_open_exits"
#: The state attribute mapping each worker slot, held weakly, to the :func:`_settled_place`
#: its last lookup found it in; memory only.
_SETTLED = "_worktree_settled"


class _Exit:
    """Whether a cleanup of a worker may have removed its folder since its slots holding this left the map.

    A deletion of the worker's Bot that closed the worker sets it too
    (:func:`fence_deleted_bot_workers`), since that removes the Bot's worktrees.
    """

    __slots__ = ("__weakref__", "cleaned")

    def __init__(self, cleaned: bool) -> None:
        self.cleaned = cleaned


def _worker_crewmate(config: Any, execution: Any) -> str:
    """The crewmate a WORKER session runs for, else ``""`` (a conductor answers ``""``)."""
    from kiro_crew.dashboard.crewmate_approval import crewmate_name_for
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if (
        getattr(execution, "selection_kind", "") != "template"
        or getattr(execution, "template_id", "") != MATE_WORKER_AGENT
    ):
        return ""
    return crewmate_name_for(config, execution)


def resolve_worker_project(
    config: Any,
    name: str,
    project: str,
    message: str,
    worker: str = "",
    moved_from_repo: str = "",
) -> "Any | None":
    """The crewmate worktree this worker turn should run in, else ``None``. Blocking.

    *worker* is the worker's slot key: a repository the edition lays out per
    worker gets this worker's own worktree. *moved_from_repo* names the
    repository a close moved *project* into the checkout of: the worktree is
    then found from that repository and *project*'s path in it, never from what
    the checkout now holds there (a folder gone, a file, a link elsewhere, another
    repository), so the worker resumes in its own worktree's same folder.
    """
    from kiro_crew import crewmate_worktree as cw
    from kiro_crew.config.loader import workspace_dir_for
    from kiro_crew.members import member_slug

    record = config.agents.get(name)
    if record is None:
        return None
    slug = member_slug(name, config)
    ws_dir = str(workspace_dir_for(getattr(record, "workspace", "") or None))
    prefix = config.agent.member_branch_prefix
    moved_rel = _moved_relpath(moved_from_repo, project)
    candidates = list(cw.paths_in(message))
    if moved_rel is not None:
        candidates.append(moved_from_repo)
    elif project:
        candidates.append(project)
    for candidate in candidates:
        try:
            found = cw.ensure(slug, ws_dir, candidate, prefix, worker)
        except cw.WorktreeRefused as exc:
            logger.warning("Bot %s: no worktree for %s: %s", name, candidate, exc)
            continue
        except Exception as exc:  # noqa: BLE001 - this candidate only; try the next
            if type(exc).__name__ == "SandboxUnavailable":
                # No sandbox for git at all: no candidate can have a worktree.
                logger.warning("Bot %s: worktree lookup failed", name, exc_info=True)
                return None
            logger.warning("Bot %s: no worktree for %s", name, candidate, exc_info=True)
            continue
        if found is None:
            continue
        if moved_rel is not None and candidate == moved_from_repo:
            return replace(found, cwd=_folder_in(found.path, moved_rel))
        real_project = os.path.realpath(project) if project else ""
        if real_project and cw._contains(found.path, real_project):
            # Already in this worktree: a path of the same repository moves nothing.
            return replace(found, cwd=project)
        return found
    return None


def _settled_place(config: Any, name: str, project: str, message: str) -> tuple | None:
    """What a lookup's answer rests on; ``None`` when *message* names a path in a checkout. Blocking.

    *project*, the nearest ``.git`` entry above it by its place, kind and identity, and
    the real path of the Bot's workspace: a worktree made again, a repository made in it
    or in its place, or a Bot whose workspace is another folder, reads otherwise.
    ``None`` too when *project* is gone.
    """
    try:
        # One at a time: a path after the first in a checkout may be on a mount that hangs.
        for path in cw.paths_in(message):
            if cw._git_can_discover(cw._nearest_dir(os.path.realpath(os.path.expanduser(path)))):
                return None
        if not os.path.isdir(project):
            return None
        real = PurePath(os.path.realpath(project))
    except (OSError, ValueError):
        return None
    checkout = None
    for folder in (real, *real.parents):
        with contextlib.suppress(OSError):
            git = os.lstat(folder / ".git")
            checkout = folder, git.st_mode, git.st_dev, git.st_ino
            break
    record = config.agents.get(name)
    workspace = loader.workspace_dir_for(getattr(record, "workspace", "") or None)
    return name, os.path.realpath(workspace), project, checkout


def _moved_relpath(repo: str, project: str) -> str | None:
    """*project*'s plain path inside *repo*, read from the path alone; ``None`` when it is not one."""
    if not repo or not project:
        return None
    from kiro_crew import crewmate_worktree as cw

    path, root = os.path.normpath(project), os.path.normpath(repo)
    if not cw._contains(root, path):
        return None
    rel = os.path.relpath(path, root)
    if rel == ".":
        return ""
    return rel if cw._plain(rel) else None


def _folder_in(worktree: str, rel: str) -> str:
    """The folder *rel* of *worktree* when it is a real folder in it, else the worktree's root."""
    from kiro_crew import crewmate_worktree as cw

    if not rel:
        return worktree
    folder = os.path.join(worktree, rel)
    if os.path.isdir(folder) and cw._contains(os.path.realpath(worktree), os.path.realpath(folder)):
        return folder
    return worktree


async def scope_worker_turn(
    state: Any, slot: Any, config: Any, execution: Any, message: str
) -> str:
    """Move *slot*'s project to its crewmate's worktree; return the new project or ``""``."""
    name = _worker_crewmate(config, execution)
    if not name:
        return ""
    before = getattr(slot, "project", "") or ""
    # Even a picked project waits: a cleanup still removing must not run under the turn.
    async with _holding_worker_key(state, slot.key) as hold:
        if _recorded_exit(state, slot) is not None:
            # Its slot was closed or archived: the turn runs where it is. A worktree
            # made or moved into now might have no cleanup left to remove it.
            return ""
        _take_moved_project(state, slot)
        settled_places = _weak_table(state, _SETTLED, weakref.WeakKeyDictionary)
        last = settled_places.pop(slot, None)
        here = getattr(slot, "project", "") or ""
        # An answer that stands was a worktree present and prepared: no git probe to rebuild it.
        # A picked project reads no path of the message, which may be on a mount that hangs.
        if (
            last is None
            or getattr(slot, "_project_picked", False)
            or last != await hold.in_thread(_settled_place, config, name, here, message or "")
        ):
            await hold.in_thread(
                _rebuild_in_place,
                config,
                name,
                slot.key,
                here,
                getattr(state, "conversation_log", None),
                _history_key(slot),
            )
        # The worker runs again, so it owes no close cleanup a crash cut short.
        await hold.in_thread(
            _clear_cleanup_pending, getattr(state, "conversation_log", None), _history_key(slot)
        )
        if getattr(slot, "_project_picked", False):
            # A project a person picked for this session is kept as it is.
            return ""
        project = getattr(slot, "project", "") or ""
        # The cleanup this turn waited for may have moved the project; the caller
        # refreshes its binding only for a project this returns.
        settled = _take_project(state, slot, project) if project != before else ""

        def lookup() -> tuple[tuple | None, Any]:
            """The place to remember, if any, and the worktree a lookup found."""
            from kiro_crew.dashboard.chat_utils import slot_history_key

            # A lookup starts 16 sandboxed processes, so its last answer stands. By choice it
            # rests on the place alone, whatever else changes: a worker the edition's layout
            # hook failed for stays in the shared worktree, a valid place to work, until the
            # place changes or a message names a path in a checkout.
            place = _settled_place(config, name, project, message or "")
            if place is not None and place == last:
                return place, None
            moved_from = _moved_checkout_repo(
                getattr(state, "conversation_log", None), slot_history_key(slot), project
            )
            found = resolve_worker_project(
                config, name, project, message or "", slot.key, moved_from
            )
            # git steps over a half-made ``.git``: the nearest one has to be the worktree's own.
            nearest = place[-1] if place else None
            if not (nearest and found and found.cwd == project):
                return None, found
            own = str(nearest[0]) == os.path.realpath(found.path)
            return (place if own and found.prepared else None), found

        place, found = await hold.in_thread(lookup)
        if place is not None:
            settled_places[slot] = place
        if found is None or found.cwd == project:
            return settled
        if getattr(slot, "_project_picked", False):
            # A pick landed during the lookup: it stands.
            return settled
        _take_project(state, slot, found.cwd)
        # Record the worktree the worker moved into, only now that it exists and the
        # saved project points at it. A resume that establishes nothing keeps its old root
        # and its saved path, so repository discovery still finds the worker's repo. A
        # folder the worker moved off (its Bot was rebound to another workspace) is only
        # noted here; the worker's close removes it (:func:`_release_prior_roots`).
        await hold.in_thread(
            _record_worktree_facts,
            getattr(state, "conversation_log", None),
            _history_key(slot),
            config,
            name,
            slot.key,
        )
    logger.info("Bot %s worker %s runs in %s (%s)", name, slot.key, found.cwd, found.branch)
    return found.cwd


def _history_key(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils import slot_history_key

    return slot_history_key(slot)


def _rebuild_in_place(
    config: Any, name: str, worker: str, project: str, log: Any, history_key: str
) -> None:
    """Make the worker's removed worktree again when its project names a folder of it. Blocking.

    Any writer may have saved the old worktree path over a close's move to the
    checkout (a slot save, a person's pick), and a restart resumes on whatever was
    saved. The repository the move recorded (``worker_checkout_repo``) is carried
    by every save, so a missing project in the worker's own folder is rebuilt at
    the same path on the worker's branch and names its folder again, a pick
    included. One outside that folder, by its real path or through a link below the
    workspace, is refused and logged; nothing is created for it. Both sides are
    compared as real paths, so a home folder reached through a link counts as the
    folder it leads to.
    """
    from kiro_crew import crewmate_worktree as cw
    from kiro_crew.config.loader import workspace_dir_for
    from kiro_crew.members import member_slug

    if not project or log is None or not history_key:
        return
    own = cw.worker_folder_for(name, config, worker)
    if own is None or not cw._contains(os.path.realpath(own), os.path.realpath(project)):
        return  # not a folder of the worker's own: the lookup handles it
    try:
        repo = (log.get_metadata(history_key) or {}).get(_MOVED_FROM_REPO)
    except Exception:  # noqa: BLE001 - nothing to rebuild from
        logger.debug("worker metadata for %s unreadable", history_key, exc_info=True)
        return
    if not isinstance(repo, str) or not repo:
        return
    record = config.agents.get(name)
    workspace = str(workspace_dir_for(getattr(record, "workspace", "") or None))
    try:
        cw.rebuild_worker_worktree(
            member_slug(name, config),
            workspace,
            repo,
            project,
            worker,
            config.agent.member_branch_prefix,
        )
    except cw.WorktreeRefused as exc:
        logger.warning("worker %s: %s is not rebuilt: %s", worker, project, exc)
    except Exception:  # noqa: BLE001 - the turn keeps its project; the lookup runs next
        logger.warning("worker %s: %s could not be rebuilt", worker, project, exc_info=True)


def _take_project(state: Any, slot: Any, project: str) -> str:
    """Put *slot* on *project*, resetting a provider started elsewhere; return *project*."""
    from kiro_crew.dashboard.chat_utils import effective_session_key

    slot.project = project
    key = effective_session_key(slot)
    sessions = getattr(state, "sessions", None)
    if sessions is not None and sessions.get_provider(key) is not None:
        from kiro_crew.dashboard.transcript_binding import arm_project_reset

        arm_project_reset(state, slot, key)
    slot._dirty = True
    push = getattr(state, "push_slots_update", None)
    if push is not None:
        try:
            push()
        except Exception:  # noqa: BLE001 - a missed push is repaired by the next one
            logger.debug("push_slots_update failed", exc_info=True)
    return project


class _KeyHold:
    """A held worker key; :meth:`in_thread` runs blocking work the hold outlasts."""

    def __init__(self) -> None:
        self.thread: asyncio.Future | None = None

    async def in_thread(self, fn: Callable[..., Any], *args: Any) -> Any:
        """``fn(*args)`` in a thread; a cancelled caller keeps the key until it returns."""
        self.thread = asyncio.ensure_future(asyncio.to_thread(fn, *args))
        return await asyncio.shield(self.thread)


def _join_queue(state: Any, worker: str) -> tuple[asyncio.Future | None, asyncio.Future]:
    """Take the next place in line for *worker*'s key, at once; ``(ahead, mine)``.

    No await, so a close's cleanup holds its place before anything that runs
    after the close can ask for the key. *mine* is done once this place is given up.
    """
    holders: dict[str, asyncio.Future] = _table(state, "_worker_key_holders")
    ahead = holders.get(worker)
    mine = asyncio.get_running_loop().create_future()
    holders[worker] = mine
    return ahead, mine


def _leave_queue(state: Any, worker: str, mine: asyncio.Future) -> None:
    """Give up a held place in *worker*'s line; the one behind it goes next."""
    if not mine.done():
        mine.set_result(None)
    holders = _table(state, "_worker_key_holders")
    if holders.get(worker) is mine:
        del holders[worker]


def _give_up_place(
    state: Any, worker: str, place: tuple[asyncio.Future | None, asyncio.Future]
) -> None:
    """Give up a place not yet reached: it passes on once the holder ahead is done."""
    ahead, mine = place
    if ahead is not None and not ahead.done():
        ahead.add_done_callback(lambda _done: _leave_queue(state, worker, mine))
    else:
        _leave_queue(state, worker, mine)


@contextlib.asynccontextmanager
async def _holding_worker_key(
    state: Any,
    worker: str,
    place: tuple[asyncio.Future | None, asyncio.Future] | None = None,
) -> AsyncIterator[_KeyHold]:
    """Hold *worker*'s key, in the order the places were taken (*place*, else a new one).

    A holder awaits nothing but its own threads, and a cleanup the starts that
    settled before it (which never ask for the key again), so a wait here always ends. A
    waiter cancelled in line passes its place on once the holder ahead is done, and
    a holder cancelled while its thread runs keeps the key until the thread returns.
    """
    ahead, mine = place if place is not None else _join_queue(state, worker)
    if ahead is not None and not ahead.done():
        try:
            await asyncio.shield(ahead)
        except asyncio.CancelledError:
            _give_up_place(state, worker, (ahead, mine))
            raise
    hold = _KeyHold()
    try:
        yield hold
    finally:
        thread = hold.thread
        if thread is not None and not thread.done():
            thread.add_done_callback(lambda _done: _leave_queue(state, worker, mine))
        else:
            _leave_queue(state, worker, mine)


def _take_moved_project(state: Any, slot: Any) -> None:
    """Put *slot* on the project its worker's cleanup moved, while it still runs on the old one."""
    moves = getattr(state, "_worker_moves", None)
    moved = moves.pop(slot.key, None) if moves else None
    if moved and _on_moved_project(slot, moved):
        slot.project = moved[1]
        slot._dirty = True


async def settle_worker_project(state: Any, slot: Any) -> bool:
    """Wait out a close cleanup of a Bot worker's key and put the slot back in its worktree.

    For a start that reads ``slot.project`` ahead of the slot's next turn (the
    eager spawn, a thread reply, a side chat): it starts only when this returns
    ``True``, and reads the project right after, with no await between. A project
    naming a removed worktree of the worker is made again first
    (:func:`_rebuild_in_place`), so no start runs in, or creates, an empty folder
    at its place. A project a close moved into the checkout is put back in the
    worker's worktree, as its next turn would, so the start reads the worker's
    files and not the checkout's; a picked project stays. ``True`` at once for a
    slot that is not a worker.

    ``False``, touching nothing, for a worker's slot that was closed
    (:func:`is_closed_worker`, read holding the key). A cleanup of the worker with a
    folder of its own, its close's or a later close's, has run since the slot left,
    so settling would make again a worktree a cleanup removed, with no cleanup left
    to remove it, and run there for a session that is gone; or a deletion of its Bot
    that closed the worker has held its key since and is removing the Bot's
    worktrees, the shared one included (:func:`fence_deleted_bot_workers`). A start
    that settled while the slot was open is ahead of the cleanup, which waits for it
    to end.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    worker = getattr(slot, "key", "") or ""
    if not worker or str(getattr(slot, "agent", "") or "") != MATE_WORKER_AGENT:
        return True
    async with _holding_worker_key(state, worker) as hold:
        if is_closed_worker(state, slot):
            return False
        _take_moved_project(state, slot)
        project = getattr(slot, "project", "") or ""
        back = await hold.in_thread(
            _settle_for_slot,
            worker,
            project,
            bool(getattr(slot, "_project_picked", False)),
            _session_key(slot),
            getattr(state, "conversation_log", None),
            _history_key(slot),
        )
        if back and not getattr(slot, "_project_picked", False) and slot.project == project:
            _take_project(state, slot, back)
        _keep_start_for_cleanup(state, worker)
    return True


def is_closed_worker(state: Any, slot: Any) -> bool:
    """Whether *slot* is a Bot worker's slot whose folder a cleanup may be removing.

    It has left ``state._slots`` (a slot still being built is registered there, so
    it counts as open), and since it left, a cleanup of its worker with a folder of
    its own (:func:`_worker_has_own_folder`) has held the worker's key
    (:func:`note_worker_exit`, :func:`_mark_exits_cleaned`): its own close's, or
    after an idle archive or a picked project's close, a later close's. Nothing
    may start there on its behalf: a side question queued behind the reply that
    was running at the close waits behind the cleanup, and the cleanup does not
    wait for it. A slot that left the map any other way, or whose worker has no
    folder of its own (the Bot's shared worktree), counts as open, unless a deletion
    of its Bot that closed the worker has held its key since
    (:func:`fence_deleted_bot_workers`).
    """
    exit_ = _recorded_exit(state, slot)
    return exit_ is not None and exit_.cleaned


def _recorded_exit(state: Any, slot: Any) -> _Exit | None:
    """*slot*'s exit record while it is out of the slot map, else ``None``.

    ``None`` for a slot in the map (one still being built included), for one that
    left it without a close or an idle archive, and for a slot that is no Bot
    worker's.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if str(getattr(slot, "agent", "") or "") != MATE_WORKER_AGENT:
        return None
    if getattr(state, "_slots", {}).get(getattr(slot, "key", "")) is slot:
        return None
    exit_: _Exit | None = getattr(state, _EXITS, {}).get(slot)
    return exit_


def note_worker_exit(state: Any, slot: Any) -> None:
    """Record that the Bot worker's slot *slot* left the slot map. Loop only.

    Called in the step that removes it (``close_slot``'s pre-pop check, through
    :func:`reserve_worker_cleanup` for a close). A start on it goes ahead
    (:func:`is_closed_worker`) until a cleanup of its worker with a folder of its
    own, or a deletion of its Bot that closed the worker, holds the worker's key
    (:func:`_mark_exits_cleaned`).
    Held weakly, so the record goes with the slot.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if str(getattr(slot, "agent", "") or "") != MATE_WORKER_AGENT:
        return
    shared = _weak_table(state, _OPEN_EXITS, weakref.WeakValueDictionary)
    exit_ = shared.get(slot.key)
    if exit_ is None:
        exit_ = shared[slot.key] = _Exit(False)
    _weak_table(state, _EXITS, weakref.WeakKeyDictionary)[slot] = exit_


def _mark_exits_cleaned(state: Any, worker: str) -> None:
    """Mark every slot of *worker* that left the map since the last such mark as closed.

    Called holding *worker*'s key: by a cleanup of a worker with a folder of its own
    before it removes anything, and by its Bot's deletion from the place it takes in
    the line before the removal reads the live workers
    (:func:`fence_deleted_bot_workers`); a slot that leaves after this shares a new
    record.
    """
    exit_ = getattr(state, _OPEN_EXITS, {}).pop(worker, None)
    if exit_ is not None:
        exit_.cleaned = True


def fence_deleted_bot_workers(state: Any, workers: Iterable[str]) -> None:
    """Count the slots of *workers*, the workers a Bot's deletion closed, as closed. Loop only.

    The deletion closes the workers its threads manage, then removes the Bot's
    worktrees, including the shared one a worker's own close cleanup leaves. It calls
    this with no await before its :func:`live_worker_keys`. Each worker's exits are
    marked (:func:`_mark_exits_cleaned`) holding the worker's key: at once when the key
    is free, else as soon as the cleanup or start holding or waiting for it is done,
    and that holder keeps the worker live for the removal. The mark covers every slot
    of the worker that left the map since the last one, an archived slot or one closed
    before a reopen included. A start on such a slot that asks for the key after this
    (:func:`settle_worker_project`) is refused, so none runs in a worktree the removal
    takes away. A slot resumed after this is a new, open slot and is not covered.
    """
    for worker in workers:
        ahead, mine = _join_queue(state, worker)
        if ahead is None or ahead.done():
            _mark_holding_key(state, worker, mine)
        else:
            ahead.add_done_callback(functools.partial(_mark_holding_key, state, worker, mine))


def _mark_holding_key(state: Any, worker: str, mine: asyncio.Future, _ahead: Any = None) -> None:
    """Mark *worker*'s exits closed from the front of its line (*mine*), then give the key up."""
    try:
        _mark_exits_cleaned(state, worker)
    finally:
        _leave_queue(state, worker, mine)


def _weak_table(state: Any, name: str, kind: type) -> Any:
    """The weak table *name* on *state*, a *kind* made once."""
    table = getattr(state, name, None)
    if table is None:
        table = kind()
        setattr(state, name, table)
    return table


def live_worker_keys(state: Any) -> frozenset[str]:
    """The slot keys whose worker may be working in its own folder now. Loop only.

    The open slots, the workers with a start still running there
    (:func:`_keep_start_for_cleanup`), and the workers whose key is held or queued
    for (a close's cleanup reserved before it hands the project over, a turn); Bot
    deletion keeps their worktrees.
    """
    return frozenset(
        (
            *getattr(state, "_slots", {}),
            *getattr(state, "_worker_starts", {}),
            *getattr(state, "_worker_key_holders", {}),
        )
    )


def _keep_start_for_cleanup(state: Any, worker: str) -> None:
    """Record the running start in *worker*'s folder until it ends; its cleanup waits for it.

    A close cancels only the slot's own turn, so a side chat or thread reply that
    settled first is still running in the folder when the cleanup comes to remove it.
    """
    task = asyncio.current_task()
    if task is None:
        return
    starts: dict[str, set[asyncio.Task]] = _table(state, "_worker_starts")
    running = starts.setdefault(worker, set())
    running.add(task)

    def _ended(done: asyncio.Task) -> None:
        running.discard(done)
        if not running and starts.get(worker) is running:
            del starts[worker]

    task.add_done_callback(_ended)


async def _until_starts_end(state: Any, worker: str) -> None:
    """Wait for the starts already running in *worker*'s folder, never cancelling one.

    Called holding *worker*'s key, so no new start can be recorded meanwhile.
    """
    me = asyncio.current_task()
    running = getattr(state, "_worker_starts", {}).get(worker, ())
    pending = {task for task in running if task is not me and not task.done()}
    if pending:
        await asyncio.wait(pending)


def _session_key(slot: Any) -> str:
    from kiro_crew.dashboard.chat_utils import effective_session_key

    return effective_session_key(slot)


def _settle_for_slot(
    worker: str, project: str, picked: bool, session_key: str, log: Any, history_key: str
) -> str:
    """The worktree folder a worker slot outside a turn goes back to, else ``""``. Blocking.

    Its Bot is read here. :func:`_rebuild_in_place` runs first; then a *project* a
    close moved into the checkout, and not *picked*, is looked up in the worker's
    worktree the way its next turn's lookup does.
    """
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.execution_context import read_session_execution

    # A start means the worker runs again, so it owes no close cleanup a crash cut short.
    _clear_cleanup_pending(log, history_key)
    try:
        config = KiroCrewConfig.load()
        name = _worker_crewmate(config, read_session_execution(session_key))
    except Exception:  # noqa: BLE001 - the start keeps its project; the turn rebuilds
        logger.warning("worker %s: its Bot was not read", worker, exc_info=True)
        return ""
    if not name:
        return ""
    _rebuild_in_place(config, name, worker, project, log, history_key)
    moved_from = "" if picked else _moved_checkout_repo(log, history_key, project)
    if not moved_from:
        return ""
    found = resolve_worker_project(config, name, project, "", worker, moved_from)
    if found is None or found.cwd == project:
        return ""
    # Record the worktree the start settled into only once it exists and is
    # selected, the way the turn's lookup does.
    _record_worktree_facts(log, history_key, config, name, worker)
    return found.cwd


def _worker_has_own_folder(worker: str, session_key: str, log: Any, history_key: str) -> bool:
    """Whether the closed *worker* has a folder of its own worktrees, there or due back. Blocking.

    Found as :func:`_release_worker` finds it, from the session's execution
    record. A folder an earlier close removed is due back while the saved project
    records that close's move (``worker_checkout_repo``): a start on the worker
    makes it again (:func:`_settle_for_slot`). ``False`` for a session that is no
    crewmate's worker, and for a worker of the Bot's shared worktree.
    """
    from kiro_crew import crewmate_worktree as cw
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.execution_context import read_session_execution

    config = KiroCrewConfig.load()
    name = _worker_crewmate(config, read_session_execution(session_key))
    facts = _recorded_worktree(log, history_key)
    # The recorded create-time folder is the one the worker actually used. The
    # current config may map the worker to a different folder (the Bot was moved to
    # another workspace) or to none (the Bot left the config), so the recorded facts
    # win and the config is only the fallback when nothing was recorded.
    own: str | None
    if facts is not None:
        own = facts["folder"]
    elif name:
        own = cw.worker_folder_for(name, config, worker)
    else:
        own = None
    if own is None:
        return False
    if os.path.lexists(own):
        return True
    meta = log.get_metadata(history_key) if log is not None and history_key else None
    repo = (meta or {}).get(_MOVED_FROM_REPO)
    return isinstance(repo, str) and bool(repo)


def _release_worker(
    log: Any,
    worker: str,
    session_key: str,
    history_key: str,
    saved: str,
) -> tuple[str, str] | None:
    """Remove *worker*'s own worktrees, when its session is a crewmate's worker. Blocking.

    *saved* is the project the closed session was saved with. The session's
    execution record is read here, durable record included, so a worker whose
    carrier is not in memory (a persistent session, or one restored after a restart
    that has run no turn) is recognised too.

    When the project sits in one of the worker's worktrees, the saved project is
    rewritten to the same folder in the repository's checkout BEFORE anything is
    removed. A restart at any point after that resumes on the checkout path, where
    the next turn's lookup reuses the worktree if it is still there and rebuilds it
    on the worker's own branch if it is gone. The move is returned as
    ``(saved, checkout)``; when the worktree is kept, the saved project goes back
    into it and ``(checkout, worktree project)`` is returned instead. A Bot that has left the config takes the same path
    through the worktree facts recorded at create time: the move needs only the
    worktree's own repository, and the removal needs only those facts. Without
    recorded facts such a close removes nothing. It runs
    holding the worker's key, so no turn of the worker runs meanwhile
    (:func:`release_closed_worker`). The folders the worker moved off after a
    rebind go first (:func:`_release_prior_roots`): a crash-orphan sweep finds the
    worker by its own folder, so that folder goes last.
    """
    if log is not None and history_key:
        _release_prior_roots(log, worker, history_key, saved)
    return _release_own_worktrees(log, worker, session_key, history_key, saved)


def _release_own_worktrees(
    log: Any,
    worker: str,
    session_key: str,
    history_key: str,
    saved: str,
) -> tuple[str, str] | None:
    """:func:`_release_worker` for the folder the worker's recorded facts name. Blocking."""
    from kiro_crew import crewmate_worktree as cw
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.execution_context import read_session_execution

    facts = _recorded_worktree(log, history_key)
    try:
        execution = read_session_execution(session_key)
        config = KiroCrewConfig.load()
        name = _worker_crewmate(config, execution)
        # Recorded facts win over the current config: the worktree to remove, and the
        # folder the saved project is tested against, are the ones the worker used,
        # not the ones the config maps it to now (a workspace change moves that path).
        own: str | None
        if facts is not None:
            own = facts["folder"]
        elif name:
            own = cw.worker_folder_for(name, config, worker)
        else:
            own = None
    except Exception:  # noqa: BLE001 - a close never fails on this
        logger.warning("worker %s: its worktrees were not looked at", worker, exc_info=True)
        return None
    if not name and facts is None:
        return None  # the Bot is gone and nothing was recorded: nothing to key on
    may_remove, move = _move_to_checkout(log, worker, history_key, saved, own)
    if not may_remove:
        return None
    if facts is not None:
        _remove_recorded_worktree(facts, worker)
    else:
        cw.remove_for_worker(name, config, worker)
    kept = _kept_worktree_holding(saved, own) if move is not None else None
    if move is not None and kept is not None:
        _, checkout = move
        # Its worktree was kept (it holds work the removal would lose), so the move
        # did not happen: the saved project named the checkout the move wrote, which
        # leads back to the worktree only where its branch can be rebuilt there. A
        # resume after a rebind cannot rebuild the branch in the new workspace, so
        # restore the saved project to the worktree itself, where its work is, and
        # drop the move's record. A later save or pick wins and is left as it is.
        # A resume that read the checkout path meanwhile is handed the restored
        # project back, as for any move.
        restored = saved if os.path.isdir(saved) else kept
        if log.update_metadata_if(
            history_key,
            {"project": restored, _MOVED_FROM_REPO: ""},
            lambda meta: meta.get("project") == checkout and not meta.get("project_picked"),
        ):
            return checkout, restored
        return None
    return move


def remove_for_deleted_bot(
    log: Any,
    name: str,
    config: Any,
    live: frozenset[str] | None,
    open_transcripts: frozenset[str] = frozenset(),
) -> tuple[list[str], list[str]] | None:
    """Remove deleted Bot *name*'s worktrees, saving its closed workers' projects first. Blocking.

    A worker whose session left the slot map without a close cleanup (an idle
    archive) still has its saved project in its own folder. Before anything is
    removed, that project is rewritten to the same folder in the repository's
    checkout with the guarded write a close uses (:func:`_move_to_checkout`), so a
    resumed transcript opens the checkout instead of a deleted folder. A worker
    whose project cannot be moved (a person's pick, a folder only its branch has)
    keeps its worktrees, as the *live* workers do. A closed session whose saved
    project is in the Bot's shared worktree is moved the same way
    (:func:`_save_shared_projects`); *open_transcripts* are the transcript keys and
    stems every open slot could be reading
    (:func:`~kiro_crew.dashboard.handlers.sessions._open_slot_transcript_keys`).
    A worker folder in a workspace the Bot was rebound away from, named by its
    worker's recorded facts, is saved and removed the same way
    (:func:`_save_left_workers`).
    A worktree the removal keeps gets its saved project back, as after a close.
    *live* ``None`` (a process with no slot map, the CLI) moves nothing: every worker's own folder stays, and so does every shared worktree a
    session's saved project names. Returns what
    :func:`~kiro_crew.crewmate_worktree.remove_for_member` returns.
    """
    from kiro_crew import crewmate_worktree as cw
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for
    from kiro_crew.members import member_slug
    from kiro_crew.platform_compat_links import is_link_or_junction

    keep = set(live or ())
    moves: list[tuple[str, str, tuple[str, str]]] = []
    sample = cw.worker_folder_for(name, config, "w")
    workers = os.path.dirname(sample) if sample and log is not None else ""
    open_folders = {cw._name(key) for key in live or ()}
    try:
        entries = sorted(os.scandir(workers), key=lambda e: e.name) if workers else []
    except OSError:
        entries = []  # the removal cannot list them either, so it removes none
    for entry in entries if live is not None else ():
        if (
            entry.name in open_folders
            or is_link_or_junction(entry.path)
            or not os.path.isdir(entry.path)
        ):
            continue
        # shortcut: the transcript is found as the dashboard key of the folder name,
        # which is the slot key for every key
        # :func:`~kiro_crew.crewmate_worktree._name` keeps as it is. A cleaned key, or a
        # worker whose transcript lives under another key (a channel-bound slot),
        # finds no saved project and its folder goes as before; record the transcript
        # key with the worktree facts if such a worker ever needs its project saved.
        history_key = _history_key_for(entry.name)
        try:
            meta, readable = _metadata_status(log, history_key)
        except Exception:  # noqa: BLE001 - a project that cannot be read keeps its folder
            meta, readable = {}, False
        if not readable:
            logger.warning("worker %s: its saved project was not read; kept", entry.name)
            keep.add(entry.name)
            continue
        saved = meta.get("project")
        saved = saved if isinstance(saved, str) else ""
        may_remove, move = _move_to_checkout(log, entry.name, history_key, saved, entry.path)
        if not may_remove:
            keep.add(entry.name)
        elif move is not None:
            moves.append((history_key, entry.path, move))
    keep_shared: set[str] = set()
    left: list[tuple[str, str]] = []
    slug = ""
    if workers:
        open_keys = open_transcripts | {_history_key_for(key) for key in live or ()}
        slug = member_slug(name, config)
        keep_shared = _save_shared_projects(
            log, os.path.dirname(workers), slug, open_keys, live is not None, moves
        )
        if live is not None:
            try:
                left = _save_left_workers(
                    log, os.path.dirname(workers), slug, open_keys, open_folders, moves
                )
            except Exception:  # noqa: BLE001 - never blocks the Bot's removal
                logger.warning("Bot %s: its workers in other workspaces were not read", name)
    trees = cw.remove_for_member(
        name,
        config,
        None if live is None else frozenset(keep),
        keep_shared=frozenset(keep_shared),
    )
    for workspace, worker in left:
        try:
            gone, stayed = _remove_left_worker(workspace, slug, worker)
        except Exception:  # noqa: BLE001 - never blocks the Bot's removal
            logger.warning(
                "worker %s: its worktrees in %s were not removed", worker, workspace, exc_info=True
            )
            continue
        if trees is not None:
            trees[0].extend(gone)
            trees[1].extend(stayed)
    for history_key, own, (saved, checkout) in moves:
        kept = _kept_worktree_holding(saved, own)
        if kept is None:
            continue
        try:
            log.update_metadata_if(
                history_key,
                {"project": saved if os.path.isdir(saved) else kept, _MOVED_FROM_REPO: ""},
                lambda meta, at=checkout: meta.get("project") == at
                and not meta.get("project_picked"),
            )
        except Exception:  # noqa: BLE001 - the checkout path it names still opens
            logger.warning("worker %s: its saved project was not restored", own, exc_info=True)
    return trees


def _may_be_bots_worker(row: dict, slug: str) -> bool:
    """Whether the listed transcript *row* may be a worker of the Bot *slug*, from the row alone.

    Only a session on the worker agent is ever scoped into a Bot's worktree
    (:func:`_worker_crewmate`), and the listing carries the agent and the slot key
    that created the session. A worker another Bot's thread created is not this
    Bot's; one with no creator, or created by a key that names no Bot's thread
    (another worker, a cron), may be. The creator's Bot is the slug its slot key
    names (:func:`~kiro_crew.members.slug_from_dm_slot_key`), so a thread on a
    memory store counts as its Bot's. A row with no agent may be too: a first
    line that cannot be read lists none, so it is read again.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT
    from kiro_crew.members import slug_from_dm_slot_key

    agent = row.get("agent")
    if not agent:
        return True
    if agent != MATE_WORKER_AGENT:
        return False
    creator = str(row.get("created_by") or "").removeprefix("dashboard:")
    creator_slug = slug_from_dm_slot_key(creator)
    return creator_slug is None or creator_slug == slug


def _save_shared_projects(
    log: Any,
    root: str,
    slug: str,
    open_keys: frozenset[str],
    may_move: bool,
    moves: list[tuple[str, str, tuple[str, str]]],
) -> set[str]:
    """Move the saved projects in the shared worktrees under *root* to the checkout. Blocking.

    *root* is Bot *slug*'s worktrees folder. The transcripts the listing says may
    be the Bot's workers (:func:`_may_be_bots_worker`) are read; each whose saved
    project sits in one of its shared worktrees (not under ``workers/``) is moved
    with :func:`_move_to_checkout`, and each move is added to *moves*. Returns the
    real paths of the shared worktrees that must stay: one a person's pick, an
    open session (*open_keys*) or an unmovable project names, every one a project
    names when moving is not allowed (*may_move* false: no slot map to tell an
    open session from a closed one), and all of them when the sessions cannot be
    listed or such a transcript cannot be read yet, since a project in them is
    then not known. A closed transcript whose first line is damaged for good
    holds no project (:func:`_first_line_is_corrupt`) and keeps nothing; an open
    one may still be working in a shared worktree, so it keeps them all. A saved
    project holding a NUL byte names no folder, so it is logged and keeps nothing.
    """
    from kiro_crew import crewmate_worktree as cw
    from kiro_crew.history_files import transcript_stem, transcript_stems
    from kiro_crew.platform_compat_links import is_link_or_junction

    try:
        shared = {
            os.path.realpath(entry.path)
            for entry in os.scandir(root)
            if entry.name != cw.WORKERS_DIR
            and not is_link_or_junction(entry.path)
            and entry.is_dir(follow_symlinks=False)
        }
    except OSError:
        return set()  # the removal cannot list them either, so it removes none
    if not shared:
        return set()
    listing = getattr(log, "list_sessions_status", None)
    try:
        rows, complete = listing() if listing is not None else ([], False)
    except Exception:  # noqa: BLE001 - an unlisted project keeps the shared worktrees
        rows, complete = [], False
    if not complete:
        logger.warning("Bot worktrees %s: sessions not all listed; shared worktrees kept", root)
        return shared
    # The listing names each transcript by its file stem, so the open sessions are
    # compared as every stem their transcript could have.
    open_stems = {stem for key in open_keys for stem in transcript_stems(key)}
    # The listing keeps a resume round-trip's stacked ``dashboard_dashboard_<name>``
    # stem, so a row is also compared in the log's canonical form.
    canonical = getattr(log, "_canonical_key", None) or (lambda stem: stem)
    candidates = {
        row["key"]
        for row in rows
        if isinstance(row.get("key"), str) and _may_be_bots_worker(row, slug)
    }
    keep: set[str] = set()
    for key in sorted(candidates):
        try:
            meta, readable = _metadata_status(log, key)
        except Exception:  # noqa: BLE001 - a project that cannot be read keeps them
            meta, readable = {}, False
        stem = transcript_stem(key)
        is_open = stem in open_stems or canonical(stem) in open_stems
        if not readable:
            if not is_open and _first_line_is_corrupt(log, key):
                # A resume reads its project from that line alone, so it has none.
                logger.warning("session %s: its first line is damaged; it holds no project", key)
                continue
            logger.warning("session %s: its saved project was not read; shared worktrees kept", key)
            return shared
        saved = meta.get("project")
        saved = saved if isinstance(saved, str) else ""
        try:
            real = os.path.realpath(saved) if saved else ""
        except ValueError:
            # A NUL byte: the path names no file, so no shared worktree either.
            logger.warning("session %s: its saved project names no folder; skipped", key)
            continue
        tree = next((t for t in shared if real and cw._contains(t, real)), None)
        if tree is None:
            continue
        if not may_move or is_open:
            keep.add(tree)
            continue
        may_remove, move = _move_to_checkout(log, key, key, saved, root)
        if not may_remove:
            keep.add(tree)
        elif move is not None:
            moves.append((key, root, move))
    return keep


def _save_left_workers(
    log: Any,
    root: str,
    slug: str,
    open_keys: frozenset[str],
    open_folders: set[str],
    moves: list[tuple[str, str, tuple[str, str]]],
) -> list[tuple[str, str]]:
    """The worker folders Bot *slug* left in other workspaces, as ``(workspace, worker)``. Blocking.

    *root* is the Bot's worktrees folder in its current workspace. A worker that ran
    in another workspace and never moved into this one (the Bot was rebound) still
    has worktree facts naming that workspace (:func:`_record_worktree_facts`), and
    so does one whose close cleanup a crash cut short there. A worker that did move
    keeps the folder it moved off among its prior roots (:func:`_prior_roots`),
    which only its close cleanup removes otherwise, so those are read the same way.
    The transcripts the
    listing says may be the Bot's workers (:func:`_may_be_bots_worker`) are read;
    a folder counts when its facts name this slug and the very folder where that
    workspace lays out this Bot's worker, outside *root*, and it is still on disk.
    Its saved project is moved to the checkout first (:func:`_move_to_checkout`),
    each move added to *moves*. A folder an open session names (*open_keys*,
    *open_folders*) or one whose project cannot be moved is left out. A transcript
    that cannot be read names no folder, and a listing that is not complete
    leaves every folder out.
    """
    from kiro_crew.history_files import transcript_stem, transcript_stems

    listing = getattr(log, "list_sessions_status", None)
    try:
        rows, complete = listing() if listing is not None else ([], False)
    except Exception:  # noqa: BLE001 - an unlisted worker's folder stays
        rows, complete = [], False
    if not complete:
        return []
    open_stems = {stem for key in open_keys for stem in transcript_stems(key)}
    canonical = getattr(log, "_canonical_key", None) or (lambda stem: stem)
    here = os.path.realpath(root)
    found: dict[str, tuple[str, str]] = {}
    held: set[str] = set()
    for row in rows:
        key = row.get("key")
        if not isinstance(key, str) or not _may_be_bots_worker(row, slug):
            continue
        try:
            meta, readable = _metadata_status(log, key)
            facts = _recorded_worktree(log, key) if readable else None
            if facts is None:
                continue
            recorded = [facts, *_prior_roots(meta)]
        except Exception:  # noqa: BLE001 - facts that cannot be read name no folder
            continue
        stem = transcript_stem(key)
        is_open = stem in open_stems or canonical(stem) in open_stems
        saved = meta.get("project")
        for workspace, folder in (p for p in (_left_folder(f, slug, here) for f in recorded) if p):
            worker = os.path.basename(folder)
            if is_open or worker in open_folders:
                held.add(folder)
                continue
            may_remove, move = _move_to_checkout(
                log, worker, key, saved if isinstance(saved, str) else "", folder
            )
            if not may_remove:
                held.add(folder)
                continue
            if move is not None:
                moves.append((key, folder, move))
            found[folder] = (workspace, worker)
    return [place for folder, place in sorted(found.items()) if folder not in held]


def _left_folder(facts: dict[str, str], slug: str, here: str) -> tuple[str, str] | None:
    """``(workspace, folder)`` when *facts* name Bot *slug*'s worker folder outside *here*, else ``None``.

    The very folder that workspace lays out for this Bot's worker, reached through
    no link below the workspace, outside the current workspace's root *here*, and
    still on disk. Facts that name no usable path name no folder.
    """
    from kiro_crew import crewmate_worktree as cw

    try:
        if facts["slug"] != slug:
            return None
        folder, workspace = facts["folder"], facts["workspace"]
        own = cw._worker_dir(workspace, slug, os.path.basename(folder))
        if (
            own != folder
            or os.path.realpath(own) != own
            or os.path.realpath(cw._root(workspace, slug)) == here
            or not os.path.isdir(own)
        ):
            return None
    except Exception:  # noqa: BLE001 - facts that cannot be read name no folder
        return None
    return workspace, folder


def _remove_left_worker(workspace: str, slug: str, worker: str) -> tuple[list[str], list[str]]:
    """Remove deleted Bot *slug*'s *worker* folder in *workspace*; ``(removed, kept)``. Blocking.

    For a folder :func:`_save_left_workers` found. Each worktree goes as a deleted
    Bot's closed worker's does: on any branch, only when ``is_provably_disposable``
    clears it. The folder is tidied once empty, then the Bot's folders above it.
    Links are not followed, and a folder that is gone removes nothing.
    """
    from kiro_crew import crewmate_worktree as cw
    from kiro_crew.platform_compat_links import is_link_or_junction

    root = cw._root(workspace, slug)
    base = cw._worker_dir(workspace, slug, worker)
    above = (os.path.dirname(root), root, os.path.dirname(base), base)
    if any(is_link_or_junction(p) for p in above) or not os.path.isdir(base):
        return [], []
    removed: list[str] = []
    kept: list[str] = []
    cw._remove_worker_dir(cw._wt(), base, removed, kept, cw._unless_disposable(None))
    for folder in (os.path.dirname(base), root):
        with contextlib.suppress(OSError):
            os.rmdir(folder)  # only once empty; rmdir never follows a link
    return removed, kept


def _first_line_is_corrupt(log: Any, history_key: str) -> bool:
    """Whether *history_key*'s first line is damaged for good, not read in flight. Blocking.

    Asked only after a status read found it unreadable. A second read that finds
    it readable means the file changed between the two reads, which counts as in
    flight, as it does for the log's writers.
    """
    from kiro_crew.history_metadata_line import METADATA_LINE_CORRUPT

    state = getattr(log, "metadata_line_state", None)
    try:
        return state is not None and state(history_key) == METADATA_LINE_CORRUPT
    except Exception:  # noqa: BLE001 - a line that cannot be told apart keeps them
        return False


def _metadata_status(log: Any, history_key: str) -> tuple[dict, bool]:
    """*history_key*'s metadata and whether its transcript could be read.

    The conversation log answers a transcript that stays unreadable after its
    retries with empty metadata, so only its status read tells that apart from a
    transcript with no saved project.
    """
    status = getattr(log, "get_metadata_status", None)
    if status is not None:
        meta, readable = status(history_key)
        return meta or {}, bool(readable)
    return log.get_metadata(history_key) or {}, True


def _kept_worktree_holding(saved: str, own: str | None) -> str | None:
    """The worktree in the worker folder *own* that holds *saved* and still stands, else ``None``.

    Found by its ``.git`` entry, from *saved*'s folder up to *own*, so a project
    folder the worker deleted or renamed inside a kept worktree still finds it.
    """
    if not own:
        return None
    from kiro_crew import crewmate_worktree as cw

    top = os.path.realpath(own)
    here = os.path.realpath(saved)
    if not cw._contains(top, here):
        return None
    while here != top and cw._contains(top, here):
        if os.path.lexists(os.path.join(here, ".git")):
            return here
        here = os.path.dirname(here)
    return None


def _move_to_checkout(
    log: Any, worker: str, history_key: str, saved: str, own: str | None
) -> tuple[bool, tuple[str, str] | None]:
    """Move the saved project *saved* out of *worker*'s folder *own*; ``(may_remove, move)``. Blocking.

    When *saved* sits in one of the worker's worktrees it is rewritten to the same
    folder in the repository's checkout, with the repository recorded
    (``worker_checkout_repo``), and *move* is ``(saved, checkout)``. *may_remove* is
    ``False`` when the worker's worktrees must stay: the project maps to no
    checkout folder, or the guarded write did not land (a later save, a pick).
    Paths are compared as real paths, so a home folder reached through a link is
    the folder it leads to. Only a project in the worker's own folder is moved:
    the Bot's shared worktree is never removed on a close, so its path stays valid.
    """
    from kiro_crew import crewmate_worktree as cw

    try:
        in_own = bool(
            saved and own and cw._contains(os.path.realpath(own), os.path.realpath(saved))
        )
        source = cw.source_path(saved) if in_own else ""
    except Exception:  # noqa: BLE001 - keep what cannot be looked at
        logger.warning("worker %s: its worktrees were not looked at", worker, exc_info=True)
        return False, None
    move = (saved, source) if source and source != saved else None
    if move is not None and not _is_checkout_folder(source):
        # A folder only the worker's branch has would resume one level up, and a
        # symlink on the way would resume outside the repository: either way the
        # worktree holding it stays.
        logger.warning(
            "worker %s: %s is not in the checkout; its worktrees are kept", worker, saved
        )
        return False, None
    if in_own and move is None:
        # The saved project names a worktree of this worker that maps to no
        # checkout (a layout other than the one the edition gives now): removing it would
        # leave the saved project on a deleted folder with nothing to rebuild from.
        logger.warning("worker %s: %s maps to no checkout; its worktrees are kept", worker, saved)
        return False, None
    if move is None:
        return True, None
    try:
        repo = cw.repo_root(saved) or ""
        if not repo or not cw._contains(repo, source):
            logger.warning(
                "worker %s: %s maps outside its repository; its worktrees are kept",
                worker,
                saved,
            )
            return False, None
        written = log.update_metadata_if(
            history_key,
            {"project": source, _MOVED_FROM_REPO: repo},
            lambda meta: meta.get("project") == saved and not meta.get("project_picked"),
        )
    except Exception:  # noqa: BLE001 - keep the worktree the saved project names
        logger.warning("worker %s: its saved project was not moved", worker, exc_info=True)
        return False, None
    if not written:
        # A later save names another project, or a person picked it since the
        # close: that close's own cleanup handles the first, and a pick is never
        # moved, so the worktree it names stays.
        return False, None
    return True, move


#: Saved-project metadata naming the repository a worker's project was moved
#: into its checkout of, so its next turn finds the worktree from the repository
#: and the folder's path, whatever the checkout holds at that path by then.
_MOVED_FROM_REPO = "worker_checkout_repo"


def _moved_checkout_repo(log: Any, history_key: str, project: str) -> str:
    """The repository *project* was moved into the checkout of on a close, else ``""``.

    Only while the saved project is still that move's path: a later save names
    another project, which the ordinary lookup handles.
    """
    if log is None or not project or not history_key:
        return ""
    try:
        meta = log.get_metadata(history_key) or {}
    except Exception:  # noqa: BLE001 - without it the ordinary lookup runs
        logger.debug("worker metadata for %s unreadable", history_key, exc_info=True)
        return ""
    repo = meta.get(_MOVED_FROM_REPO)
    if not isinstance(repo, str) or meta.get("project") != project:
        return ""
    return repo


#: Create-time facts that key a worker's worktree removal, recorded whenever a turn
#: or a start scopes the worker into its own worktree. The close removes the
#: worktree through these, so it works once the Bot has left the live config (a
#: crew delete, or a reload that drops it): resolving name -> slug needs the Bot in
#: the current config, which a close after its deletion cannot rely on.
_WT_SLUG = "worker_wt_slug"
_WT_WORKSPACE = "worker_wt_workspace"
_WT_PREFIX = "worker_wt_prefix"
_WT_FOLDER = "worker_wt_folder"


def _record_worktree_facts(log: Any, history_key: str, config: Any, name: str, worker: str) -> None:
    """Record the facts :func:`_release_worker` keys *worker*'s removal on.

    Written while the Bot *name* is still in *config*. Best-effort: a record that
    is not written only falls the close back to the config path. When the facts
    recorded before name another folder (the Bot was rebound to another
    workspace), that folder joins the worker's prior roots in the same write, so
    the worker's close still finds and removes it (:func:`_release_prior_roots`).
    Nothing is removed here: the worker is running, and its saved project may still
    name the folder it is moving off until the slot is saved.
    """
    if log is None or not history_key or not name or not worker:
        return
    try:
        from kiro_crew import crewmate_worktree as cw
        from kiro_crew.config import loader
        from kiro_crew.members import member_slug

        folder = cw.worker_folder_for(name, config, worker)
        if not folder:
            return
        record = config.agents.get(name)
        workspace = str(loader.workspace_dir_for(getattr(record, "workspace", "") or None))
        prefix = (
            getattr(getattr(config, "agent", None), "member_branch_prefix", "") or cw.BRANCH_PREFIX
        )
        meta = log.get_metadata(history_key) or {}
        fields: dict[str, Any] = {
            _WT_SLUG: member_slug(name, config),
            _WT_WORKSPACE: workspace,
            _WT_PREFIX: prefix,
            _WT_FOLDER: folder,
        }
        prior = _facts_in(meta)
        priors = [p for p in _prior_roots(meta) if not _same_folder(p["folder"], folder)]
        if prior is not None and not _same_folder(prior["folder"], folder):
            priors = [p for p in priors if not _same_folder(p["folder"], prior["folder"])]
            priors.append(prior)
        dropped = priors[:-_MAX_PRIOR_ROOTS]
        if priors or meta.get(_WT_PRIOR):
            fields[_WT_PRIOR] = [_as_record(p) for p in priors[-_MAX_PRIOR_ROOTS:]]
        log.update_metadata(history_key, fields)
        if dropped:
            # Past the cap the oldest roots go unrecorded and no cleanup finds them,
            # so name them for removal by hand.
            logger.warning(
                "worker %s: %d earlier worktree folder(s) past the %d kept go unrecorded; "
                "no cleanup removes them, so they stay on disk: %s",
                worker,
                len(dropped),
                _MAX_PRIOR_ROOTS,
                [p["folder"] for p in dropped],
            )
    except Exception:  # noqa: BLE001 - the close falls back to the config path
        logger.debug("worker %s: its worktree facts were not recorded", worker, exc_info=True)


def _recorded_worktree(log: Any, history_key: str) -> dict[str, str] | None:
    """The create-time worktree facts recorded for a worker, or ``None`` if incomplete.

    ``{"slug", "workspace", "folder", "prefix"}``; keyed on at the close so the
    recorded folder can be removed after its Bot has left the config.
    """
    if log is None or not history_key:
        return None
    try:
        meta = log.get_metadata(history_key) or {}
    except Exception:  # noqa: BLE001 - the close falls back to the config path
        return None
    return _facts_in(meta)


def _facts_in(meta: Any) -> dict[str, str] | None:
    """The worktree facts *meta* (a transcript's metadata, or one prior root) holds, else ``None``."""
    if not isinstance(meta, dict):
        return None
    slug, workspace, folder = meta.get(_WT_SLUG), meta.get(_WT_WORKSPACE), meta.get(_WT_FOLDER)
    if not (isinstance(slug, str) and slug and isinstance(workspace, str) and workspace):
        return None
    if not (isinstance(folder, str) and folder):
        return None
    prefix = meta.get(_WT_PREFIX)
    return {
        "slug": slug,
        "workspace": workspace,
        "folder": folder,
        "prefix": prefix if isinstance(prefix, str) and prefix else "",
    }


def _remove_recorded_worktree(facts: dict[str, str], worker: str) -> None:
    """Remove *worker*'s worktrees from recorded *facts*, needing no live config. Never raises."""
    from kiro_crew import crewmate_worktree as cw

    try:
        cw.remove_worker_worktrees(
            facts["workspace"], facts["slug"], worker, facts["prefix"] or cw.BRANCH_PREFIX
        )
    except Exception:  # noqa: BLE001 - a close never fails on this
        logger.warning(
            "worker %s: its worktrees were not removed from its facts", worker, exc_info=True
        )


#: The worker folders a worker moved off (its Bot was rebound to another workspace),
#: each as recorded facts, removed by the worker's next cleanup.
_WT_PRIOR = "worker_wt_prior"
#: Most prior roots kept per worker; the oldest is dropped first and then only lingers.
_MAX_PRIOR_ROOTS = 8


def _as_record(facts: dict[str, str]) -> dict[str, str]:
    """*facts* in the metadata shape :func:`_facts_in` reads back."""
    return {
        _WT_SLUG: facts["slug"],
        _WT_WORKSPACE: facts["workspace"],
        _WT_PREFIX: facts["prefix"],
        _WT_FOLDER: facts["folder"],
    }


def _prior_roots(meta: Any) -> list[dict[str, str]]:
    """The well-formed prior roots recorded in *meta*, oldest first."""
    recorded = meta.get(_WT_PRIOR) if isinstance(meta, dict) else None
    if not isinstance(recorded, list):
        return []
    return [facts for facts in map(_facts_in, recorded) if facts is not None]


def _same_folder(first: str, second: str) -> bool:
    """Whether two folder paths lead to the same place, read as real paths."""
    return os.path.realpath(first) == os.path.realpath(second)


def _release_prior_roots(log: Any, worker: str, history_key: str, saved: str) -> None:
    """Remove the worker folders *worker* moved off, keeping any a saved project names. Blocking.

    Runs holding the worker's key, from its close cleanup or a crash-orphan sweep. A
    prior root is kept when its recorded workspace leads somewhere else now, when the
    folder the worker runs in now is the same folder, or
    when *saved* (the project the session closed on) or the transcript's saved project,
    read here, lies inside it: the worker's last save may predate its move. Each
    removal is the close's own (:func:`_remove_recorded_worktree`, gated by
    ``is_provably_disposable`` on the worker's branch), and a root that still stands
    afterwards stays recorded for the next cleanup. Never raises.
    """
    from kiro_crew import crewmate_worktree as cw

    try:
        meta = log.get_metadata(history_key) or {}
        priors = _prior_roots(meta)
        if not priors:
            return
        current = _facts_in(meta)
        named = [p for p in (saved, meta.get("project")) if isinstance(p, str) and p]
        left: list[dict[str, str]] = []
        for prior in priors:
            folder = os.path.realpath(prior["folder"])
            # The removal finds the folder from the workspace again, and a workspace
            # link may lead somewhere else by then, such as the current folder.
            target = cw._worker_dir(prior["workspace"], prior["slug"], worker)
            if (
                not _same_folder(target, folder)
                or (current is not None and _same_folder(current["folder"], folder))
                or any(cw._contains(folder, os.path.realpath(path)) for path in named)
            ):
                left.append(prior)
                continue
            _remove_recorded_worktree(prior, worker)
            if os.path.lexists(prior["folder"]):
                left.append(prior)
        log.update_metadata_if(
            history_key,
            {_WT_PRIOR: [_as_record(p) for p in left]},
            lambda _meta: True,
            require_existing=True,
        )
    except Exception:  # noqa: BLE001 - a prior root that is not removed only lingers
        logger.warning(
            "worker %s: its prior worktree roots were not removed", worker, exc_info=True
        )


#: The slot key and session key of a worker whose close cleanup has started and not
#: yet finished, so a crash in between leaves a record a later sweep finds.
_CLEANUP_PENDING = "worker_cleanup_pending"
_CLEANUP_SESSION = "worker_cleanup_session"


def _note_cleanup_pending(log: Any, history_key: str, worker: str, session_key: str) -> None:
    """Record that *worker*'s close cleanup is under way. Blocking; never raises."""
    try:
        log.update_metadata_if(
            history_key,
            {_CLEANUP_PENDING: worker, _CLEANUP_SESSION: session_key},
            lambda _meta: True,
            require_existing=True,
        )
    except Exception:  # noqa: BLE001 - the cleanup still runs; a crash now only lingers
        logger.warning("worker %s: its pending cleanup was not recorded", worker, exc_info=True)


def _clear_cleanup_pending(log: Any, history_key: str) -> None:
    """Drop the pending-cleanup record of *history_key*, when there is one. Blocking; never raises."""
    if log is None or not history_key:
        return
    try:
        if (log.get_metadata(history_key) or {}).get(_CLEANUP_PENDING):
            log.update_metadata_if(
                history_key,
                {_CLEANUP_PENDING: "", _CLEANUP_SESSION: ""},
                lambda meta: bool(meta.get(_CLEANUP_PENDING)),
                require_existing=True,
            )
    except Exception:  # noqa: BLE001 - a record left behind makes a sweep look again
        logger.debug("pending cleanup of %s was not cleared", history_key, exc_info=True)


def _crash_orphans(log: Any, history_key: str, worker: str) -> list[tuple[str, str, str]]:
    """The other workers of *worker*'s Bot whose close cleanup a crash cut short. Blocking.

    Listed from the folder beside *worker*'s recorded one, as ``(worker, history key,
    session key)``. A worker folder counts only when its transcript holds a pending
    cleanup naming that very worker (:func:`_note_cleanup_pending`) and worktree facts
    naming that very folder, so an idle-archived or never-closed worker is never one.
    Links are not followed. Never raises.
    """
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for
    from kiro_crew.platform_compat_links import is_link_or_junction

    found: list[tuple[str, str, str]] = []
    try:
        facts = _recorded_worktree(log, history_key)
        if facts is None:
            return found
        workers = os.path.dirname(facts["folder"])
        if is_link_or_junction(workers) or not os.path.isdir(workers):
            return found
        entries = sorted(os.scandir(workers), key=lambda e: e.name)
    except Exception:  # noqa: BLE001 - nothing listed, nothing swept
        logger.debug("worker %s: its Bot's worker folders were not listed", worker, exc_info=True)
        return found
    own = os.path.basename(facts["folder"])
    for entry in entries:
        if entry.name == own or is_link_or_junction(entry.path) or not entry.is_dir():
            continue
        other_key = _history_key_for(entry.name)
        try:
            meta, readable = _metadata_status(log, other_key)
        except Exception:  # noqa: BLE001 - a transcript that cannot be read keeps its folder
            continue
        recorded = _facts_in(meta)
        session_key = meta.get(_CLEANUP_SESSION)
        if (
            readable
            and meta.get(_CLEANUP_PENDING) == entry.name
            and isinstance(session_key, str)
            and session_key
            and recorded is not None
            and _same_folder(recorded["folder"], entry.path)
        ):
            found.append((entry.name, other_key, session_key))
    return found


def _is_live_worker(state: Any, worker: str) -> bool:
    """Whether *worker* has an open slot, a running start, or a held or queued key. Loop only."""
    return worker in live_worker_keys(state)


def _still_owed(log: Any, worker: str, history_key: str) -> bool:
    """Whether *worker*'s transcript still holds its pending-cleanup record. Blocking.

    A resumed worker's turn drops it (:func:`scope_worker_turn`), and then the
    sweep leaves the worker as it is, as it does when the transcript cannot be read.
    """
    meta, readable = _metadata_status(log, history_key)
    return readable and meta.get(_CLEANUP_PENDING) == worker


def _release_orphan(log: Any, worker: str, session_key: str, history_key: str) -> Any:
    """Run the close cleanup a crash cut short for *worker*; its move, else ``None``. Blocking.

    The cleanup is the close's own (:func:`_release_worker`, which moves the saved
    project before it removes anything), and the record is dropped once it has run.
    When the transcript cannot be read now, or the record is gone from it, nothing
    is removed and the record stays: without the saved project the move cannot run.
    """
    meta, readable = _metadata_status(log, history_key)
    if not readable or meta.get(_CLEANUP_PENDING) != worker:
        return None
    saved = meta.get("project")
    move = _release_worker(
        log, worker, session_key, history_key, saved if isinstance(saved, str) else ""
    )
    _clear_cleanup_pending(log, history_key)
    return move


async def _sweep_crash_orphans(state: Any, log: Any, history_key: str, worker: str) -> None:
    """Finish the close cleanups a crash cut short for *worker*'s Bot's other workers.

    Run by a worker's close cleanup once it gives up its own key. Each orphan's
    liveness is read on the loop as its own key is taken (:func:`_holding_worker_key`):
    a worker with an open slot, a running start, or a held or queued key is skipped
    and keeps its record, and for any other one the key makes a resume's turn and
    starts wait until the cleanup has moved its project and removed. Never raises.
    """
    try:
        orphans = await asyncio.to_thread(_crash_orphans, log, history_key, worker)
    except Exception:  # noqa: BLE001 - nothing swept
        return
    for other, other_key, session_key in orphans:
        # Read in the step that takes the key, with no await between: from here on
        # the key holds back every turn and start of *other* until the cleanup ends.
        if _is_live_worker(state, other):
            continue
        place = _join_queue(state, other)
        try:
            async with _holding_worker_key(state, other, place) as hold:
                if not await hold.in_thread(_still_owed, log, other, other_key):
                    continue
                _mark_exits_cleaned(state, other)
                move = await hold.in_thread(_release_orphan, log, other, session_key, other_key)
                if move:
                    _remember_move(state, other, move)
        except Exception:  # noqa: BLE001 - one orphan's failure leaves the rest to sweep
            logger.warning(
                "worker %s: its crash-orphaned worktrees were not swept", other, exc_info=True
            )


def _is_checkout_folder(source: str) -> bool:
    """Whether *source* is a real folder of the checkout :func:`source_path` named.

    That path is the checkout's real path joined with the worktree-relative
    subfolder, so it equals its own real path unless a component on the way is
    a symlink, which could lead out of the repository or into another one.
    """
    return os.path.isdir(source) and os.path.realpath(source) == os.path.normpath(source)


def _on_moved_project(slot: Any, move: tuple[str, str]) -> bool:
    """Whether *slot* still runs in the project *move* came from, and no person picked it."""
    return not getattr(slot, "_project_picked", False) and getattr(slot, "project", "") == move[0]


def _table(state: Any, name: str) -> dict:
    """The per-worker table *name* on *state*, made once; never replaced, even when empty."""
    table = getattr(state, name, None)
    if table is None:
        table = {}
        setattr(state, name, table)
    return table


def _remember_move(state: Any, worker: str, move: tuple[str, str]) -> None:
    """Point a live slot of *worker* still on the moved project at its new path, else keep it.

    A kept move waits in ``state._worker_moves`` for the worker's next turn (a resume
    still building its slot is not in the map yet). The table keeps at most
    :data:`_MAX_KEPT_MOVES` entries, dropping the oldest first; one dropped only
    loses the in-memory shortcut, since the saved project was rewritten already.
    """
    live = getattr(state, "_slots", {}).get(worker)
    if live is not None and getattr(live, "_project_picked", False):
        return  # a person's pick stands over any cleanup's move
    if live is not None and _on_moved_project(live, move):
        live.project = move[1]
        live._dirty = True
        return
    moves: dict[str, tuple[str, str]] = _table(state, "_worker_moves")
    moves.pop(worker, None)
    moves[worker] = move
    while len(moves) > _MAX_KEPT_MOVES:
        moves.pop(next(iter(moves)))


#: A close cleanup's place in its worker's line, taken by :func:`reserve_worker_cleanup`.
CleanupPlace = tuple[asyncio.Future | None, asyncio.Future]


def reserve_worker_cleanup(state: Any, slot: Any) -> CleanupPlace | None:
    """Take *slot*'s close cleanup's place in its worker's line; ``None`` when none will run.

    Called with no await between it and the removal of *slot* from the slot map,
    so the cleanup is in line before anything can reopen the worker: a resume and
    its turn then wait for the cleanup whatever the rest of the close awaits. The
    place goes to :func:`release_closed_worker` once the close commits, or to
    :func:`cancel_worker_cleanup` when it does not. Only a crewmate's worker whose
    project no person picked gets one, since no worktree is applied over a pick.
    Either way *slot*'s exit is recorded (:func:`note_worker_exit`): it counts as
    closed once a cleanup of the worker with a folder of its own, or a deletion of
    its Bot that closed the worker, has held the key.
    """
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    if str(getattr(slot, "agent", "") or "") != MATE_WORKER_AGENT:
        return None
    note_worker_exit(state, slot)
    if getattr(slot, "_project_picked", False):
        return None
    return _join_queue(state, slot.key)


def cancel_worker_cleanup(state: Any, slot: Any, place: CleanupPlace | None) -> None:
    """Give up a reserved cleanup place for a close that did not commit."""
    if place is not None:
        _give_up_place(state, slot.key, place)


def release_closed_worker(
    state: Any, slot: Any, session_key: str, place: CleanupPlace | None = None
) -> None:
    """Remove a closed worker's own worktrees in the background; a crewmate's workers only.

    Called once *slot*'s close has committed, with the session key it ran under
    and the place :func:`reserve_worker_cleanup` took at the removal (taken here
    when the caller took none). Nothing runs when a person picked its project. The
    cleanup holds the worker's key until the project it moved is handed over
    (:func:`_holding_worker_key`); two closes in quick succession clean up one
    after the other. The Bot's shared worktrees are left alone: they go with the Bot.
    """
    from kiro_crew.dashboard.chat_utils import slot_history_key

    worker = slot.key
    if place is None:
        place = reserve_worker_cleanup(state, slot)
    if place is None:
        return
    log, history_key = state.conversation_log, slot_history_key(slot)
    owns = functools.partial(_worker_has_own_folder, worker, session_key, log, history_key)
    release = functools.partial(
        _release_worker,
        log,
        worker,
        session_key,
        history_key,
        getattr(slot, "project", "") or "",
    )
    pending = functools.partial(_note_cleanup_pending, log, history_key, worker, session_key)
    finished = functools.partial(_clear_cleanup_pending, log, history_key)
    sweep = functools.partial(_sweep_crash_orphans, state, log, history_key, worker)
    task = asyncio.create_task(
        _clean_up(
            state, worker, place, owns, release, pending=pending, finished=finished, sweep=sweep
        )
    )
    background = getattr(state, "_background_tasks", None)
    if background is not None:
        background.add(task)
        task.add_done_callback(background.discard)


async def _clean_up(
    state: Any,
    worker: str,
    place: tuple[asyncio.Future | None, asyncio.Future],
    owns: Callable[[], bool],
    release: Callable[[], tuple[str, str] | None],
    *,
    pending: Callable[[], None] | None = None,
    finished: Callable[[], None] | None = None,
    sweep: Callable[[], Awaitable[None]] | None = None,
) -> None:
    """Run *release* holding *worker*'s key at *place*, then hand its move over.

    *owns* tells, off the loop, whether the worker has a folder of its own
    worktrees, there or due back (:func:`_worker_has_own_folder`). Without one
    there is nothing to remove and nothing a start would make again, so the
    cleanup ends there: it waits for no start and leaves the closed slot counting
    as open. *pending* records durably, before the cleanup waits for anything,
    that it is under way, and *finished* drops that record once *release* has
    returned, so a crash in between leaves a record. *sweep* then runs, with the
    key given up, to finish the cleanups such crashes left for the Bot's other
    workers (:func:`_sweep_crash_orphans`).
    """
    async with _holding_worker_key(state, worker, place) as hold:
        try:
            has_folder = await hold.in_thread(owns)
        except Exception:  # noqa: BLE001 - an unknown answer cleans up as for a folder
            has_folder = True
        if not has_folder:
            return
        _mark_exits_cleaned(state, worker)
        if pending is not None:
            await hold.in_thread(pending)
        await _until_starts_end(state, worker)
        try:
            move = await hold.in_thread(release)
        except Exception:  # noqa: BLE001 - a failed cleanup moves nothing
            logger.warning("worker %s: its close cleanup failed", worker, exc_info=True)
            return
        if finished is not None:
            await hold.in_thread(finished)
        if move:
            _remember_move(state, worker, move)
    if sweep is not None:
        await sweep()

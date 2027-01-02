"""One chat's whole spawn tree: what of it still has work, and a stop of what one press owns.

Both read the truth, by the parent and root session that a run and a waiting row carry: the
registered runs, the reports and follow-ups still out, the admission window, the starts in
flight and the task store's waiting rows. The published queue depth is not read: it lags,
and it names one parent. Work is ``(id, parent, root)``: *root* is ``None`` where only an id
and a parent are known.

Fields of the manager this module uses. Writes: ``_teardown_cancelled_ids``. Reads:
``_agents``, ``_dismissed_held_infos``, ``_followup_watchers``, ``_followup_watcher_infos``,
``_report_owners``, ``_run_task_owners``, ``_starting_claim_parents``,
``_batched_stop_parents``, ``_retained_claims``.
"""

from __future__ import annotations

import asyncio
from typing import Any

from .admission.taskq_bridge import _in_memory_queued_entries

_Work = tuple[str, str, "str | None"]


def _records(manager: Any) -> dict[str, Any]:
    """The runs this process still has a record of, ended ones too."""
    held = (manager._agents, manager._dismissed_held_infos, manager._followup_watcher_infos)
    infos = [info for some in held for info in some.values()]
    return {info.id: info for info in [*infos, *manager._report_owners.values()]}


def _key(info: Any) -> str:
    """The session *info*'s own sub-agents name as their parent."""
    return info.conversation_key or f"subagent:{info.id}"


def _of(infos: Any) -> list[_Work]:
    return [(i.id, i.parent_session_key, i.root_session_key) for i in infos]


def _in_memory(manager: Any) -> list[_Work]:
    """All work in this process: a report still to come is work of its run."""
    infos = _records(manager)
    out = [(task, info.id) for task, info in manager._report_owners.items()]
    out += [(task, run) for run, task in manager._followup_watchers.items()]
    going = {run for task, run in out if not task.done()}
    work = _of(i for i in infos.values() if not i.done or i._digest_held_at > 0 or i.id in going)
    filed = [*manager._starting_claim_parents.items(), *manager._batched_stop_parents.items()]
    filed += [owner for task, owner in manager._run_task_owners.items() if not task.done()]
    filed += [(run, claim[0].parent_session_key) for run, claim in manager._retained_claims.items()]
    work += [(run, parent, None) for run, parent in filed]
    names = ("_preassigned_id", "parent_session_key", "_root_session_key")
    for entry in _in_memory_queued_entries(manager):
        if entry.get("_resume_id"):
            continue  # a registered run that asks for its lane back
        run, parent, root = (str(entry.get(name) or "") for name in names)
        work.append((run, parent, root))
    return [item for item in work if item[0]]


async def _all(manager: Any) -> list[_Work]:
    """All work, the task store's waiting rows included. Raises when the store is unreadable."""
    from kiro_crew import taskq

    store = manager._admission.taskq_store()
    if store is None:
        if unavailable := manager._admission.taskq_required_but_unavailable():
            raise taskq.TaskStoreUnavailable(unavailable)
        return _in_memory(manager)
    rows = await store.run(
        store.list_pending,
        taskq.KIND_SUBAGENT,
        include_admitted=True,
        exclude_admitted_ids=list(manager._agents),
    )
    waiting = [(r.id, r.session_key, str(r.params.get("_root_session_key") or "")) for r in rows]
    # Read after the store: a row that became a run meanwhile is in one of the two.
    return waiting + _in_memory(manager)


def _under(manager: Any, root: str, work: list[_Work]) -> tuple[set[str], set[str]]:
    """The ids of *work* in *root*'s tree, and those that nobody can place yet.

    A run has one owner: the root its record or its row was filed with, wherever else it
    shows. Another chat can go on with a sub-agent of this one, so the parent decides only for
    one filed with none. A start in flight can have neither record nor row to ask.
    """
    infos = _records(manager).values()
    keys = {root, *(_key(i) for i in infos if root in (i.parent_session_key, i.root_session_key))}
    roots: dict[str, str] = {}
    for run, _parent, of in [*work, *_of(infos)]:
        if of is not None:
            roots[run] = roots.get(run) or of
    ours, unplaced = set(), set()
    for run, parent, _root in work:
        owner = roots.get(run)
        if owner == root or not owner and (parent == root or run in roots and parent in keys):
            ours.add(run)
        elif owner is None and parent in keys:
            unplaced.add(run)
    return ours, unplaced


def root_of_session(manager: Any, session_key: str) -> str:
    """The chat whose tree the sub-agent session *session_key* is in, or ``""``: of a run this
    process still has a record of."""
    for info in _records(manager).values():
        if session_key in (_key(info), f"subagent:{info.id}"):
            return str(info.root_session_key or info.parent_session_key or "")
    return ""


async def tree_at_work(manager: Any, root: str) -> set[str]:
    """The ids of *root*'s tree with work left. Raises when the store cannot be read."""
    ours, unplaced = _under(manager, root, await _all(manager))
    return ours | unplaced


class TreeStop:
    """What one press of Stop owns of *root*'s tree: a set of ids, taken at the press.

    While the chat is kept for the Stop no other work can start in it, so all that is found
    there joins them. After :meth:`close` none does, but for a start already seen that could
    not be placed. So a row that only a store nobody could read all that time knows is not the
    Stop's: it starts later, with no desktop. No report or follow-up of an owned run is delivered, whenever it
    comes.
    """

    def __init__(self, manager: Any, root: str) -> None:
        self._manager, self._root = manager, root
        self.ids: set[str] = set()
        #: The records of owned runs: a card the person dismisses takes the manager's.
        self._infos: dict[str, Any] = {}
        #: Owned runs whose process has ended, is not this gateway's to end, or cannot be told.
        self._settled: set[str] = set()
        self._open = True
        #: Starts in flight that may be of this tree: waited for until they can be placed.
        self._unplaced: set[str] = set()
        self._take(_in_memory(manager))

    def close(self) -> None:
        """The chat takes other work from now on."""
        self._take(_in_memory(self._manager))
        self._open = False

    def _take(self, work: list[_Work], *, whole: bool = False) -> dict[str, str]:
        """Own what of *work* is this press's; owned id -> parent for what has work left.
        *whole*: *work* is all there is, the store's too."""
        manager, infos = self._manager, _records(self._manager)
        if not self._open:
            seen = self.ids | self._unplaced
            work = [item for item in work if item[0] in seen]
        known = _of(i for i in infos.values() if self._open or i.id in self._unplaced)
        found, unplaced = _under(manager, self._root, work + known)
        self._unplaced = (unplaced if whole else self._unplaced | unplaced) - found
        fresh = [infos[run] for run in found - self.ids if run in infos]
        self.ids |= found
        # The gate a parent's end marks: every delivery of a run asks it.
        manager._teardown_cancelled_ids.update(self.ids)
        manager._cancellation.disarm_followups(fresh)
        self._infos.update((run, info) for run, info in infos.items() if run in self.ids)
        for info in self._infos.values():
            if info.done and info._digest_held_at > 0:
                manager.suppress_retired_delivery(info)
                manager._teardown_cancelled_ids.add(info.id)
        return {run: parent for run, parent, _root in work if run in self.ids}

    async def look(self) -> bool:
        """One pass: stop what is owned; ``True`` when nothing of it was left. Call it again
        otherwise, also after it raised (the store could not be read)."""
        # What this process knows of does not wait for the store, nor the store for its end.
        ending = asyncio.ensure_future(self._end(self._take(_in_memory(self._manager))))
        try:
            left = self._take(await _all(self._manager), whole=True)
        finally:
            await ending
        await self._end(left)
        return not (left or self._unplaced) and await self._processes_ended()

    async def _end(self, runs: dict[str, str]) -> None:
        """Cancel owned *runs*. What fails, or has no answer yet, the next look finds."""
        manager = self._manager

        async def end(run: str, parent: str) -> None:
            # Asked in the same step as the cancel: a start in flight can be over by then.
            info = manager._agents.get(run)
            if manager._admission.starting_claim_of(run) or (info is not None and not info.done):
                await manager.cancel(run)
            elif info is None and run not in manager._batched_stop_parents:
                # A waiting row: its cancel goes through the store's own thread.
                await manager.cancel_queued(run, parent)

        await asyncio.gather(*(end(*item) for item in runs.items()), return_exceptions=True)

    async def _processes_ended(self) -> bool:
        """Whether no owned run's process may still be running. One whose kill failed gets the
        kill that an earlier gateway's leftover gets; one nobody can tell to be the run's is
        never signalled, and is waited for as long as its pid lives. One with no record of a
        pid is waited for as long as the chat is kept."""
        from ..subagent import read_state

        infos = self._infos.values()
        unsure = [i for i in infos if i.process_stop_unconfirmed and i.id not in self._settled]
        for info in unsure:
            if info._late_kill is None or info._late_kill.done():
                state = await asyncio.to_thread(read_state, info.id)
                if not (state or {}).get("pid"):
                    # Nobody can tell which process it was, and no later look may.
                    if not self._open:
                        self._settled.add(info.id)
                    continue
                outcome = await self._manager._end_orphan_process(
                    info.id, state, reason=f"stopped subagent {info.id}'s process outlived its kill"
                )
                if outcome in (None, "killed", "refused"):
                    self._settled.add(info.id)
        return all(info.id in self._settled for info in unsure)


__all__ = ["TreeStop", "root_of_session", "tree_at_work"]

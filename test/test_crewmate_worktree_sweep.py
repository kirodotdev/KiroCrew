# SPDX-License-Identifier: Apache-2.0
"""A worker's worktrees still go after a crash cut its close cleanup short, or a rebind moved it.

A close cleanup records in the worker's transcript that it is under way until it has
run. The next close cleanup of another worker of the same Bot finishes one that a
crash left behind, holding that worker's own key, so a worker resumed meanwhile waits
for it and then starts back in its own worktree. A worker that moves into a folder in
another workspace (its Bot was rebound) keeps the folder it moved off recorded, and
its close removes that folder only once no saved project names it. What a close does
on its own is covered in ``test_crewmate_worktree_close``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from types import SimpleNamespace

import pytest
from crewmate_worktree_helpers import (  # noqa: F401 - fixtures
    _commit_in,
    _git,
    _init,
    edition_runtime_fixture,
    git_here_fixture,
    repo_fixture,
)
from test_crewmate_worktree import _scope_env
from test_crewmate_worktree_close import _Slot
from test_crewmate_worktree_workers import _HANG_SECS, _close_reads, _MetaLog, _PerWorker

from kiro_crew import crewmate_worktree as cw
from kiro_crew.mate_worker import MATE_WORKER_AGENT


class _FlakyLog(_MetaLog):
    """A log whose transcripts in ``unreadable`` read as the real log reads them then.

    The plain read answers empty metadata and the status read says unreadable.
    """

    def __init__(self) -> None:
        super().__init__()
        self.unreadable: set[str] = set()

    def get_metadata(self, key) -> dict:
        return {} if key in self.unreadable else super().get_metadata(key)

    def get_metadata_status(self, key) -> tuple[dict, bool]:
        if key in self.unreadable:
            return {}, False
        return super().get_metadata(key), True


def _state(log: _MetaLog) -> SimpleNamespace:
    return SimpleNamespace(
        sessions=SimpleNamespace(get_provider=lambda _k: None),
        conversation_log=log,
        _slots={},
        _worker_starts={},
        _background_tasks=set(),
        get_slot=lambda _k: None,
    )


def _worker(key: str, project: str) -> _Slot:
    return _Slot(key=key, agent=MATE_WORKER_AGENT, project=project, _dirty=False)


async def _open_in_worktree(scope, state, config, key: str, repo: str) -> _Slot:
    """Open worker *key*, run a turn that moves it into its own worktree, and save its project."""
    slot = _worker(key, repo)
    state._slots[key] = slot
    await scope.scope_worker_turn(state, slot, config, None, f"edit {repo}/docs")
    await asyncio.to_thread(
        state.conversation_log.update_metadata, scope._history_key(slot), {"project": slot.project}
    )
    return slot


def _crashed_mid_cleanup(scope, state, slot: _Slot) -> None:
    """*slot*'s close committed and its cleanup recorded itself, then the gateway stopped."""
    del state._slots[slot.key]
    scope._note_cleanup_pending(
        state.conversation_log, scope._history_key(slot), slot.key, f"dashboard:{slot.key}"
    )


async def _close(scope, state, slot: _Slot) -> None:
    """Close *slot* the way ``close_slot`` does once it commits, and wait for its cleanup."""
    del state._slots[slot.key]
    scope.release_closed_worker(state, slot, f"dashboard:{slot.key}")
    await asyncio.wait_for(asyncio.gather(*state._background_tasks), _HANG_SECS)


@pytest.fixture(name="bot")
def bot_fixture(repo, tmp_path, monkeypatch, edition_runtime):
    """A Bot whose edition gives each worker its own worktree; ``(scope, state, config, ws)``."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    _scope, config = _scope_env(monkeypatch, ws)
    _close_reads(monkeypatch, config, name="Atlas")
    return scope, _state(_FlakyLog()), config, ws


@pytest.mark.asyncio
async def test_a_close_finishes_the_cleanup_a_crash_cut_short_for_another_worker(repo, bot):
    """The orphan's project moves to the checkout before its clean worktree goes."""
    scope, state, config, ws = bot
    orphan = await _open_in_worktree(scope, state, config, "w2", repo)
    worktree = cw.worker_path_for(ws, "atlas", "w2", ("src", "tasklog"))
    _crashed_mid_cleanup(scope, state, orphan)
    closing = await _open_in_worktree(scope, state, config, "w1", repo)

    await _close(scope, state, closing)

    assert not os.path.exists(worktree)
    meta = state.conversation_log.get_metadata(scope._history_key(orphan))
    assert meta["project"] == os.path.join(os.path.realpath(repo), "docs")
    assert meta[scope._MOVED_FROM_REPO] == os.path.realpath(repo)
    assert not meta[scope._CLEANUP_PENDING]


@pytest.mark.asyncio
async def test_a_worker_resumed_during_the_sweep_waits_and_starts_back_in_its_worktree(
    repo, bot, monkeypatch
):
    """A resume while the orphan's worktree is being removed never runs in it.

    The orphan is resumed as the sweep starts on it, after every liveness read the sweep
    made. Its turn must wait for the orphan's key and then rebuild the worktree on its
    branch, with its commit; a sweep that read liveness once and held only the closing
    worker's key lets the turn settle in the worktree just before the removal takes it.
    """
    scope, state, config, ws = bot
    orphan = await _open_in_worktree(scope, state, config, "w2", repo)
    worktree = cw.worker_path_for(ws, "atlas", "w2", ("src", "tasklog"))
    _commit_in(worktree, "work.txt", "the orphan's commit")
    _crashed_mid_cleanup(scope, state, orphan)
    closing = await _open_in_worktree(scope, state, config, "w1", repo)
    loop = asyncio.get_running_loop()
    resumed = _worker("w2", "")
    turns: list[asyncio.Task] = []

    async def resume() -> None:
        resumed.project = state.conversation_log.get_metadata(scope._history_key(resumed))[
            "project"
        ]
        state._slots["w2"] = resumed
        ahead = getattr(state, "_worker_key_holders", {}).get("w2")
        turns.append(
            asyncio.create_task(scope.scope_worker_turn(state, resumed, config, None, "carry on"))
        )
        await asyncio.sleep(0)
        if ahead is None or ahead.done():
            await turns[0]  # nothing holds its key: the turn runs now, in the worktree

    move = scope._move_to_checkout

    def move_with_a_resume(log, worker, history_key, saved, own):
        if worker == "w2" and not turns:
            asyncio.run_coroutine_threadsafe(resume(), loop).result(_HANG_SECS)
        return move(log, worker, history_key, saved, own)

    monkeypatch.setattr(scope, "_move_to_checkout", move_with_a_resume)

    await _close(scope, state, closing)

    assert turns, "the sweep never reached the orphan"
    await asyncio.wait_for(turns[0], _HANG_SECS)
    assert os.path.isdir(resumed.project)
    assert cw._contains(worktree, os.path.realpath(resumed.project))
    assert "the orphan's commit" in _git(resumed.project, "log", "--format=%s")


@pytest.mark.asyncio
async def test_an_open_or_archived_worker_is_never_swept(repo, bot):
    """Only a worker whose cleanup recorded itself and has an open slot nowhere is swept."""
    scope, state, config, ws = bot
    reopened = await _open_in_worktree(scope, state, config, "w2", repo)
    archived = await _open_in_worktree(scope, state, config, "w3", repo)
    log = state.conversation_log
    scope._note_cleanup_pending(log, scope._history_key(reopened), "w2", "dashboard:w2")
    del state._slots["w3"]  # an idle archive: no cleanup ran, none is owed
    closing = await _open_in_worktree(scope, state, config, "w1", repo)

    await _close(scope, state, closing)

    assert os.path.isdir(cw.worker_path_for(ws, "atlas", "w2", ("src", "tasklog")))
    assert os.path.isdir(cw.worker_path_for(ws, "atlas", "w3", ("src", "tasklog")))
    assert log.get_metadata(scope._history_key(reopened))[scope._CLEANUP_PENDING] == "w2"
    assert log.get_metadata(scope._history_key(archived))["project"] == archived.project


@pytest.mark.asyncio
async def test_a_swept_orphan_holding_work_keeps_it_and_its_project(repo, bot):
    """The sweep removes nothing ``is_provably_disposable`` does not clear."""
    scope, state, config, ws = bot
    orphan = await _open_in_worktree(scope, state, config, "w2", repo)
    edited = os.path.join(orphan.project, "a.md")
    with open(edited, "a", encoding="utf-8") as fh:
        fh.write("work the worker has not committed\n")
    _crashed_mid_cleanup(scope, state, orphan)
    closing = await _open_in_worktree(scope, state, config, "w1", repo)

    await _close(scope, state, closing)

    assert "not committed" in open(edited, encoding="utf-8").read()
    meta = state.conversation_log.get_metadata(scope._history_key(orphan))
    assert meta["project"] == orphan.project and not meta[scope._CLEANUP_PENDING]


@pytest.mark.asyncio
async def test_a_swept_orphan_someone_locked_keeps_its_worktree(repo, bot):
    """A lock the gateway did not write keeps the worktree, as on a close."""
    scope, state, config, ws = bot
    orphan = await _open_in_worktree(scope, state, config, "w2", repo)
    worktree = cw.worker_path_for(ws, "atlas", "w2", ("src", "tasklog"))
    _git(repo, "worktree", "lock", "--reason", "kept by hand", worktree)
    _crashed_mid_cleanup(scope, state, orphan)
    closing = await _open_in_worktree(scope, state, config, "w1", repo)

    await _close(scope, state, closing)

    assert os.path.isdir(worktree)
    assert state.conversation_log.get_metadata(scope._history_key(orphan))["project"] == (
        orphan.project
    )


@pytest.mark.asyncio
async def test_an_orphan_whose_transcript_turns_unreadable_after_the_owed_check_keeps_its_worktree(
    repo, bot, monkeypatch
):
    """Without the saved project the move cannot run, so nothing is removed and the record stays.

    The real log answers an unreadable transcript with empty metadata from its plain
    read; only its status read tells that apart. Removing on that empty answer would
    leave the resumed worker on a deleted folder with nothing to rebuild it from.
    """
    scope, state, config, ws = bot
    orphan = await _open_in_worktree(scope, state, config, "w2", repo)
    worktree = cw.worker_path_for(ws, "atlas", "w2", ("src", "tasklog"))
    hk = scope._history_key(orphan)
    _crashed_mid_cleanup(scope, state, orphan)
    closing = await _open_in_worktree(scope, state, config, "w1", repo)
    log = state.conversation_log
    owed = scope._still_owed

    def owed_then_unreadable(*args):
        answer = owed(*args)
        log.unreadable.add(hk)  # the next read of the transcript fails its retries
        return answer

    monkeypatch.setattr(scope, "_still_owed", owed_then_unreadable)

    await _close(scope, state, closing)

    log.unreadable.discard(hk)
    meta = await asyncio.to_thread(log.get_metadata, hk)
    assert os.path.isdir(worktree)
    assert meta["project"] == orphan.project
    assert meta[scope._CLEANUP_PENDING] == "w2"


@pytest.mark.asyncio
async def test_a_resumed_workers_turn_drops_the_cleanup_it_no_longer_owes(repo, bot):
    scope, state, config, ws = bot
    orphan = await _open_in_worktree(scope, state, config, "w2", repo)
    _crashed_mid_cleanup(scope, state, orphan)
    resumed = _worker("w2", orphan.project)
    state._slots["w2"] = resumed

    await scope.scope_worker_turn(state, resumed, config, None, "carry on")

    meta = state.conversation_log.get_metadata(scope._history_key(resumed))
    assert not meta[scope._CLEANUP_PENDING]
    assert os.path.isdir(resumed.project)


@pytest.mark.asyncio
async def test_a_resume_that_rebuilds_a_removed_folder_drops_the_cleanup_record(repo, bot):
    """A crash after the removal but before the record was dropped leaves no folder to look at.

    The resumed turn's lookup makes the worktree again, and that worker runs there
    now, so the record goes with the facts it writes; left behind, a later idle
    archive of the worker would be swept as if it had been closed.
    """
    scope, state, config, ws = bot
    orphan = await _open_in_worktree(scope, state, config, "w2", repo)
    hk = scope._history_key(orphan)
    log = state.conversation_log
    folder = cw.worker_folder_for("Atlas", config, "w2")
    del state._slots["w2"]
    await asyncio.to_thread(scope._release_worker, log, "w2", "dashboard:w2", hk, orphan.project)
    # The gateway stopped after the removal, before the record was dropped.
    await asyncio.to_thread(scope._note_cleanup_pending, log, hk, "w2", "dashboard:w2")
    assert not os.path.lexists(folder)
    resumed = _worker("w2", (await asyncio.to_thread(log.get_metadata, hk))["project"])
    state._slots["w2"] = resumed

    await scope.scope_worker_turn(state, resumed, config, None, "carry on")

    assert os.path.isdir(resumed.project) and cw._contains(folder, resumed.project)
    assert not (await asyncio.to_thread(log.get_metadata, hk))[scope._CLEANUP_PENDING]


@pytest.mark.asyncio
async def test_a_reopened_worker_that_only_ran_a_start_is_not_swept_once_archived(repo, bot):
    """An eager spawn, side chat or thread reply runs the worker again, so it owes no cleanup.

    Left with its record, the worker would be swept as if it had been closed once
    the idle sweep archived it, against the archive's promise to keep its worktrees.
    """
    scope, state, config, ws = bot
    orphan = await _open_in_worktree(scope, state, config, "w2", repo)
    worktree = cw.worker_path_for(ws, "atlas", "w2", ("src", "tasklog"))
    _crashed_mid_cleanup(scope, state, orphan)
    hk = scope._history_key(orphan)
    reopened = _worker(
        "w2", (await asyncio.to_thread(state.conversation_log.get_metadata, hk))["project"]
    )
    state._slots["w2"] = reopened
    # Its own task, as a start runs: the start counts as running until that task ends.
    assert await asyncio.create_task(scope.settle_worker_project(state, reopened))
    await asyncio.sleep(0)  # the ended task's done callback drops its running start
    assert "w2" not in state._worker_starts
    del state._slots["w2"]  # the idle sweep archives it
    scope.note_worker_exit(state, reopened)
    closing = await _open_in_worktree(scope, state, config, "w1", repo)

    await _close(scope, state, closing)

    assert os.path.isdir(worktree)
    assert not scope.is_closed_worker(state, reopened)


@pytest.mark.asyncio
async def test_a_turn_after_a_rebind_its_lookup_cannot_move_drops_the_record(
    repo, tmp_path, bot, monkeypatch
):
    """The record goes even when the folder the current config names does not exist."""
    scope, state, config, _ws = bot
    current, _ws_a, ws_b = _rebound(monkeypatch, tmp_path)
    orphan = await _open_in_worktree(scope, state, config, "w2", repo)
    _crashed_mid_cleanup(scope, state, orphan)
    current[0] = ws_b  # rebound; the branch stays checked out in A, so B cannot be made
    resumed = _worker("w2", orphan.project)
    state._slots["w2"] = resumed
    assert not os.path.lexists(cw.worker_folder_for("Atlas", config, "w2"))

    await scope.scope_worker_turn(state, resumed, config, None, "carry on")

    assert cw._contains(os.path.realpath(_ws_a), os.path.realpath(resumed.project))
    meta = await asyncio.to_thread(state.conversation_log.get_metadata, scope._history_key(resumed))
    assert not meta[scope._CLEANUP_PENDING]


class _GatewayStopped(Exception):
    """The gateway stopped at this point of a cleanup."""


@pytest.mark.asyncio
async def test_a_stop_before_the_own_folder_goes_leaves_the_worker_findable_with_no_prior_root(
    repo, tmp_path, bot, monkeypatch
):
    """Prior roots go before the worker's own folder.

    A sweep finds a crash orphan only by its own folder, so a gateway stopped
    between the two removals must leave that folder, with nothing else owed.
    Removing the own folder first would leave the old workspace's worktree with no
    folder to find the worker by.
    """
    scope, state, config, _ws = bot
    current, ws_a, ws_b = _rebound(monkeypatch, tmp_path)
    other = _init(tmp_path / "shared" / "notes")
    slot = await _open_in_worktree(scope, state, config, "w1", repo)
    hk = scope._history_key(slot)
    current[0] = ws_b
    await scope.scope_worker_turn(state, slot, config, None, f"edit {other}")
    log = state.conversation_log
    await asyncio.to_thread(log.update_metadata, hk, {"project": slot.project})

    def stopped(*_args):
        raise _GatewayStopped()

    monkeypatch.setattr(scope, "_release_own_worktrees", stopped)
    with pytest.raises(_GatewayStopped):
        await asyncio.to_thread(scope._release_worker, log, "w1", "dashboard:w1", hk, slot.project)

    assert not os.path.exists(cw._worker_dir(ws_a, "atlas", "w1"))
    assert os.path.isdir(slot.project)  # the folder a sweep finds the worker by
    assert scope._prior_roots(await asyncio.to_thread(log.get_metadata, hk)) == []


def test_prior_roots_past_the_cap_are_named_in_a_warning_before_they_are_dropped(caplog):
    """A dropped prior root is never cleaned up, so the record that drops it says which."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    log = _MetaLog()
    cap = scope._MAX_PRIOR_ROOTS
    folders = [f"/ws-{n}/worktrees/atlas/workers/w1" for n in range(cap + 1)]
    log.update_metadata(
        "dashboard:w1",
        {
            scope._WT_PRIOR: [
                {
                    scope._WT_SLUG: "atlas",
                    scope._WT_WORKSPACE: f"/ws-{n}",
                    scope._WT_PREFIX: cw.BRANCH_PREFIX,
                    scope._WT_FOLDER: folder,
                }
                for n, folder in enumerate(folders[:cap])
            ],
            scope._WT_SLUG: "atlas",
            scope._WT_WORKSPACE: f"/ws-{cap}",
            scope._WT_PREFIX: cw.BRANCH_PREFIX,
            scope._WT_FOLDER: folders[cap],
        },
    )
    config = SimpleNamespace(
        agents={"Atlas": SimpleNamespace(workspace="")},
        agent=SimpleNamespace(member_branch_prefix=cw.BRANCH_PREFIX),
    )
    caplog.set_level(logging.WARNING, logger=scope.__name__)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(cw, "worker_folder_for", lambda *_a: "/ws-new/worktrees/atlas/workers/w1")
        mp.setattr("kiro_crew.members.member_slug", lambda *_a: "atlas")
        mp.setattr("kiro_crew.config.loader.workspace_dir_for", lambda _w: "/ws-new")
        scope._record_worktree_facts(log, "dashboard:w1", config, "Atlas", "w1")

    kept = [p["folder"] for p in scope._prior_roots(log.get_metadata("dashboard:w1"))]
    assert kept == folders[1:]
    warnings = [r for r in caplog.records if r.name == scope.__name__]
    assert len(warnings) == 1 and folders[0] in warnings[0].getMessage()


@pytest.mark.asyncio
async def test_a_prior_root_whose_workspace_link_now_leads_elsewhere_is_kept(
    repo, tmp_path, bot, monkeypatch
):
    """The removal finds a prior root from its workspace again; one that moved is left alone.

    The Bot ran through a workspace link, was rebound to the link's new target, and
    the link now leads to the folder the worker runs in: removing by the recorded
    workspace would take the current worktree.
    """
    from kiro_crew.config import loader

    scope, state, config, _ws = bot
    ws_a, ws_b, link = (str(tmp_path / n) for n in ("ws-a", "ws-b", "ws-link"))
    os.makedirs(ws_a)
    os.symlink(ws_a, link)
    current = [link]
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: current[0])
    other = _init(tmp_path / "shared" / "notes")
    slot = await _open_in_worktree(scope, state, config, "w1", repo)
    hk = scope._history_key(slot)
    log = state.conversation_log
    assert scope._recorded_worktree(log, hk)["workspace"] == link
    current[0] = ws_b
    await scope.scope_worker_turn(state, slot, config, None, f"edit {other}")
    in_b = slot.project
    os.remove(link)
    os.symlink(ws_b, link)  # the link now leads to the workspace the worker runs in
    await asyncio.to_thread(log.update_metadata, hk, {"project": in_b})

    await asyncio.to_thread(scope._release_prior_roots, log, "w1", hk, in_b)

    assert os.path.isdir(in_b)
    assert [p["folder"] for p in scope._prior_roots(log.get_metadata(hk))] == [
        cw._worker_dir(ws_a, "atlas", "w1")
    ]


@pytest.mark.asyncio
async def test_a_close_cleanup_records_itself_until_it_has_run(repo, bot, monkeypatch):
    """The record is written before the removal and dropped after it, so a crash leaves it."""
    scope, state, config, ws = bot
    closing = await _open_in_worktree(scope, state, config, "w1", repo)
    hk = scope._history_key(closing)
    seen: list[str] = []
    release = scope._release_worker

    def reading_the_record(log, worker, session_key, history_key, saved):
        seen.append(log.get_metadata(history_key).get(scope._CLEANUP_PENDING))
        return release(log, worker, session_key, history_key, saved)

    monkeypatch.setattr(scope, "_release_worker", reading_the_record)

    await _close(scope, state, closing)

    assert seen == ["w1"]
    assert state.conversation_log.get_metadata(hk)[scope._CLEANUP_PENDING] == ""


def _rebound(monkeypatch, tmp_path):
    """Point the Bot's workspace at A now; ``(current, ws_a, ws_b)``, *current* switchable."""
    from kiro_crew.config import loader

    ws_a, ws_b = str(tmp_path / "ws-a"), str(tmp_path / "ws-b")
    current = [ws_a]
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: current[0])
    return current, ws_a, ws_b


@pytest.mark.asyncio
async def test_a_rebind_move_keeps_the_old_root_until_the_saved_project_leaves_it(
    repo, tmp_path, bot, monkeypatch
):
    """The folder a rebound worker moves off stays while its saved project still names it.

    The worker runs in workspace A on one repository, its Bot is rebound to B, and its
    next turn moves it into a worktree of another repository in B. Its saved project
    still names A until the slot is saved: removing A at the move would leave a
    gateway stopped then resuming on a deleted folder. Its close, after the save,
    removes A.
    """
    scope, state, config, _ws = bot
    current, ws_a, _ws_b = _rebound(monkeypatch, tmp_path)
    other = _init(tmp_path / "shared" / "notes")
    slot = await _open_in_worktree(scope, state, config, "w1", repo)
    in_a = slot.project
    hk = scope._history_key(slot)

    current[0] = str(tmp_path / "ws-b")  # the owner rebinds Atlas
    await scope.scope_worker_turn(state, slot, config, None, f"edit {other}")

    assert cw._contains(os.path.realpath(current[0]), os.path.realpath(slot.project))
    assert state.conversation_log.get_metadata(hk)["project"] == in_a
    assert os.path.isdir(in_a)  # a resume from the last save still opens it

    # The close's save.
    await asyncio.to_thread(state.conversation_log.update_metadata, hk, {"project": slot.project})
    await _close(scope, state, slot)

    assert not os.path.exists(cw.worker_path_for(ws_a, "atlas", "w1", ("src", "tasklog")))
    assert scope._prior_roots(state.conversation_log.get_metadata(hk)) == []


@pytest.mark.asyncio
async def test_a_prior_root_a_saved_project_names_is_kept_by_the_cleanup(
    repo, tmp_path, bot, monkeypatch
):
    """A cleanup after a crash that beat the slot's save keeps the folder its project is in."""
    scope, state, config, _ws = bot
    current, ws_a, _ws_b = _rebound(monkeypatch, tmp_path)
    other = _init(tmp_path / "shared" / "notes")
    slot = await _open_in_worktree(scope, state, config, "w1", repo)
    in_a = slot.project
    hk = scope._history_key(slot)
    current[0] = str(tmp_path / "ws-b")
    await scope.scope_worker_turn(state, slot, config, None, f"edit {other}")

    scope._release_worker(state.conversation_log, "w1", "dashboard:w1", hk, in_a)

    assert os.path.isdir(in_a)
    priors = scope._prior_roots(state.conversation_log.get_metadata(hk))
    assert [p["folder"] for p in priors] == [cw._worker_dir(ws_a, "atlas", "w1")]


@pytest.mark.asyncio
async def test_the_same_folder_reached_through_a_link_is_no_prior_root(repo, tmp_path, bot):
    """Facts naming the worker's folder through a link are the folder it runs in, not one it left."""
    scope, state, config, ws = bot
    slot = await _open_in_worktree(scope, state, config, "w1", repo)
    hk = scope._history_key(slot)
    log = state.conversation_log
    folder = scope._recorded_worktree(log, hk)["folder"]
    link = str(tmp_path / "ws-link")
    os.symlink(ws, link)
    through_link = folder.replace(os.path.realpath(ws), link)
    assert through_link != folder and os.path.realpath(through_link) == folder
    await asyncio.to_thread(log.update_metadata, hk, {scope._WT_FOLDER: through_link})

    scope._record_worktree_facts(log, hk, config, "Atlas", "w1")

    assert scope._prior_roots(log.get_metadata(hk)) == []
    assert os.path.isdir(slot.project)

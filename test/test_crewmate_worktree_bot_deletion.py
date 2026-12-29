# SPDX-License-Identifier: Apache-2.0
"""Deleting a Bot saves its closed sessions' projects before its worktrees go.

A closed session's saved project may sit in a worker's own worktree or in the
Bot's shared one. Bot deletion moves it to the same folder in the repository's
checkout first, so a resumed transcript opens a folder that exists, and keeps a
worktree it cannot prove nothing will resume into. The per-worker layout itself
is covered in ``test_crewmate_worktree_workers``.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from crewmate_worktree_helpers import (  # noqa: F401 - fixtures
    _init,
    edition_runtime_fixture,
    git_here_fixture,
    repo_fixture,
)
from test_crewmate_worktree import _scope_env
from test_crewmate_worktree_workers import _PerWorker

from kiro_crew import crewmate_worktree as cw
from kiro_crew.history_files import transcript_stem
from kiro_crew.history_search import SessionCatalogProjection
from kiro_crew.mate_worker import MATE_WORKER_AGENT


class _KeyedLog:
    """The conversation log's metadata, per transcript key, with its guarded write.

    Its listing names each transcript by its file stem, as the real log's does, and
    every read and write finds a transcript by either its key or that stem.
    """

    def __init__(
        self, meta: dict[str, dict], unreadable: tuple[str, ...] = (), corrupt: bool = False
    ) -> None:
        self.meta = meta
        self.unreadable = {transcript_stem(key) for key in unreadable}
        self.corrupt = corrupt

    def get_metadata_status(self, key: str) -> tuple[dict, bool]:
        if transcript_stem(key) in self.unreadable:
            return {}, False
        return self.get_metadata(key), True

    def metadata_line_state(self, key: str) -> str:
        from kiro_crew.history_metadata_line import METADATA_LINE_CORRUPT, METADATA_LINE_TRANSIENT

        return METADATA_LINE_CORRUPT if self.corrupt else METADATA_LINE_TRANSIENT

    _canonical_key = staticmethod(SessionCatalogProjection._canonical_key)

    def _stored(self, key: str) -> str:
        stem = transcript_stem(key)
        return next((k for k in self.meta if transcript_stem(k) == stem), key)

    def get_metadata(self, key: str) -> dict:
        return dict(self.meta.get(self._stored(key), {}))

    def list_sessions_status(self) -> tuple[list[dict], bool]:
        return [
            {"key": transcript_stem(key), **{f: m[f] for f in ("agent", "created_by") if f in m}}
            for key, m in self.meta.items()
        ], True

    def update_metadata_if(self, key: str, fields: dict, guard) -> bool:
        if not guard(self.get_metadata(key)):
            return False
        self.meta.setdefault(self._stored(key), {}).update(fields)
        return True

    def update_metadata(self, key: str, fields: dict) -> None:
        self.meta.setdefault(self._stored(key), {}).update(fields)


class _UnreadableLog(_KeyedLog):
    """A log whose transcript stays unreadable after its retries: empty metadata, as the real one."""

    def get_metadata(self, key: str) -> dict:
        return {}

    def get_metadata_status(self, key: str) -> tuple[dict, bool]:
        return {}, False


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["nothing", "an edit", "a pick", "an unreadable transcript"])
async def test_bot_deletion_saves_an_archived_workers_project_before_its_worktree_goes(
    repo, tmp_path, monkeypatch, edition_runtime, held
):
    """An idle archive left the worker's saved project in its own worktree.

    Deleting the Bot moves that project to the same folder in the checkout before
    the clean worktree goes, so a resumed transcript opens a folder that exists. A
    worktree the removal keeps (it holds an edit) gets its project back, and a
    person's pick is never moved, so the worktree it names stays. A transcript that
    cannot be read keeps its worker's worktree, since its project is not known.
    """
    from kiro_crew.dashboard.handlers import agents as agents_mod

    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    own = cw.ensure("atlas", ws, os.path.join(repo, "docs"), worker="w1")
    if held == "an edit":
        with open(os.path.join(own.path, "docs", "a.md"), "w", encoding="utf-8") as fh:
            fh.write("unsaved work\n")
    _scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda _slug: False)
    saved = {"project": own.cwd, "project_picked": held == "a pick"}
    log_kind = _UnreadableLog if held == "an unreadable transcript" else _KeyedLog
    log = log_kind({"dashboard:w1": dict(saved)})
    state = SimpleNamespace(_slots={}, conversation_log=log)

    await agents_mod._remove_member_leftovers("Atlas", config, "", None, "dashboard", state=state)

    meta = log.meta["dashboard:w1"]
    if held == "nothing":
        assert not os.path.exists(own.path)
        assert meta["project"] == os.path.join(os.path.realpath(repo), "docs")
        assert os.path.isdir(meta["project"])
    else:
        assert os.path.isdir(own.cwd) and meta["project"] == own.cwd


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "saved",
    ["a NUL byte", "a NUL byte with no gateway state", "a very long path", "a folder elsewhere"],
)
async def test_bot_deletion_skips_a_saved_project_that_names_no_folder(
    repo, tmp_path, monkeypatch, edition_runtime, caplog, saved
):
    """A listed worker's saved project that names no folder in the shared worktree is skipped.

    A path holding a NUL byte names no file at all, so it names no shared worktree:
    it is logged and skipped, and the rest of the deletion runs as for any other
    worker, down to the private template copy. A very long path or a folder outside
    the workspace names none either and is passed over the same way. Another closed
    worker whose project is in the shared worktree is still moved to the checkout.
    """
    import logging

    import kiro_crew.history as history
    from kiro_crew.dashboard.handlers import agents as agents_mod

    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    shared = cw.ensure("atlas", ws, os.path.join(repo, "docs"))
    _scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda _slug: False)
    bad = {
        "a very long path": str(tmp_path / ("y" * 5000)),
        "a folder elsewhere": str(tmp_path / "elsewhere"),
    }.get(saved, shared.cwd + "\0")
    worker = {"agent": MATE_WORKER_AGENT, "created_by": "member-atlas"}
    log = _KeyedLog(
        {
            "dashboard:w1": {"project": bad, **worker},
            "dashboard:w2": {"project": shared.cwd, **worker},
        }
    )
    monkeypatch.setattr(history, "ConversationLog", lambda: log)
    state = SimpleNamespace(_slots={}, conversation_log=log)

    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.crewmate_worktree_scope"):
        try:
            if saved == "a NUL byte with no gateway state":
                report = await agents_mod._remove_member_leftovers("Atlas", config, "", None, "cli")
            else:
                report = await agents_mod._remove_member_leftovers(
                    "Atlas", config, "", None, "dashboard", state=state
                )
        except Exception as exc:  # noqa: BLE001 - the teardown documents it never raises
            pytest.fail(f"the Bot's teardown raised {exc!r}")

    assert ("failed", "worktree", "") not in report
    assert log.meta["dashboard:w1"]["project"] == bad
    assert ("names no folder" in caplog.text) == saved.startswith("a NUL byte")
    if saved == "a NUL byte with no gateway state":
        assert os.path.isdir(shared.cwd)  # the CLI keeps what a saved project names
        assert log.meta["dashboard:w2"]["project"] == shared.cwd
    else:
        checkout = os.path.join(os.path.realpath(repo), "docs")
        assert not os.path.exists(shared.path)
        assert log.meta["dashboard:w2"]["project"] == checkout


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "held",
    [
        "nothing",
        "an edit",
        "a pick",
        "an unreadable transcript",
        "an unreadable first line",
        "a damaged first line",
        "an open session with a damaged first line",
        "an open session",
        "an open session under a stacked stem",
        "an open channel-bound session",
        "another Bot's worker",
        "a memory-store thread's worker",
        "no worker",
        "no gateway state",
    ],
)
async def test_bot_deletion_saves_a_shared_worktree_workers_project_before_the_worktree_goes(
    repo, tmp_path, monkeypatch, edition_runtime, held
):
    """A closed worker that ran in the Bot's shared worktree left its saved project there.

    Deleting the Bot moves that project to the same folder in the checkout before
    the clean shared worktree goes, as it does for a worker's own worktree, so a
    resumed transcript opens a folder that exists; a worker of its own on the same
    Bot is saved alongside. A shared worktree the removal keeps (it holds an edit)
    gets the project back. A person's pick, an open session there (a channel-bound
    one by its channel transcript, one listed under a resume's stacked stem by its
    canonical name), or a transcript that cannot be read keeps the
    shared worktree and leaves the project as it is, and so does a listed transcript
    whose first line cannot be read yet, which may be the Bot's. A first line
    damaged for good holds no project, so it keeps nothing, unless its session is
    open and may still be working there. Another Bot's worker is not
    read; one the Bot's thread on a memory store created is saved like any
    other. With no gateway state (the CLI), whose sessions cannot be told open or
    closed, the transcripts are read from disk and the shared worktree a saved
    project names stays. A Bot with no worker in it still loses its clean shared
    worktree.
    """
    import kiro_crew.history as history
    from kiro_crew.dashboard.handlers import agents as agents_mod

    edition_runtime(_PerWorker())
    ws = str(tmp_path / "ws-atlas")
    shared = cw.ensure("atlas", ws, os.path.join(repo, "docs"))
    own = cw.ensure("atlas", ws, os.path.join(repo, "docs"), worker="w1")
    if held == "an edit":
        with open(os.path.join(shared.path, "docs", "b.md"), "w", encoding="utf-8") as fh:
            fh.write("unsaved work\n")
    _scope, config = _scope_env(monkeypatch, ws)
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda _slug: False)
    worker = {"agent": MATE_WORKER_AGENT, "created_by": "member-atlas"}
    meta = {"dashboard:w1": {"project": own.cwd, **worker}}
    key = {
        "an open channel-bound session": "slack:123.4",
        "an open session under a stacked stem": "dashboard:dashboard_w2",
    }.get(held, "dashboard:w2")
    if held != "no worker":
        creator = {
            "another Bot's worker": "member-other",
            "a memory-store thread's worker": "member-atlas.memory-store1",
        }.get(held, "member-atlas")
        meta[key] = {
            "project": shared.cwd,
            "project_picked": held == "a pick",
            "agent": MATE_WORKER_AGENT,
            "created_by": creator,
        }
    damaged = ("an unreadable first line", "a damaged first line")
    if held in (*damaged, "an open session with a damaged first line"):
        meta["dashboard:w3"] = {}  # the listing reads no agent or creator from it
    log_kind = _UnreadableLog if held == "an unreadable transcript" else _KeyedLog
    corrupt = held in ("a damaged first line", "an open session with a damaged first line")
    log = log_kind(meta, ("dashboard:w3",), corrupt=corrupt)
    slots = {}
    if held in ("an open session", "an open session under a stacked stem"):
        slots = {"w2": SimpleNamespace(key="w2")}
    elif held == "an open session with a damaged first line":
        slots = {"w3": SimpleNamespace(key="w3")}
    elif held == "an open channel-bound session":
        slots = {"w9": SimpleNamespace(key="w9", linked_session_key=key)}
    state = SimpleNamespace(_slots=slots, conversation_log=log)
    monkeypatch.setattr(history, "ConversationLog", lambda: log)

    if held == "no gateway state":
        await agents_mod._remove_member_leftovers("Atlas", config, "", None, "cli")
    else:
        await agents_mod._remove_member_leftovers(
            "Atlas", config, "", None, "dashboard", state=state
        )

    checkout = os.path.join(os.path.realpath(repo), "docs")
    moved_like_nothing = ("nothing", "a memory-store thread's worker", "a damaged first line")
    if held in (*moved_like_nothing, "no worker", "another Bot's worker"):
        assert not os.path.exists(shared.path) and not os.path.exists(own.path)
        assert log.meta["dashboard:w1"]["project"] == checkout
    if held in moved_like_nothing:
        assert log.meta[key]["project"] == checkout and os.path.isdir(checkout)
        assert log.meta[key]["worker_checkout_repo"] == os.path.realpath(repo)
    elif held == "another Bot's worker":
        assert log.meta[key]["project"] == shared.cwd
    elif held != "no worker":
        assert os.path.isdir(shared.cwd) and log.meta[key]["project"] == shared.cwd


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "held",
    [
        "nothing",
        "a crash after the move",
        "an edit",
        "an open session",
        "an unreadable transcript",
        "facts naming another Bot's folder",
        "the old workspace gone",
        "facts holding a NUL",
        "no gateway state",
    ],
)
async def test_bot_deletion_removes_a_workers_worktree_left_in_the_workspace_it_was_rebound_from(
    repo, tmp_path, monkeypatch, edition_runtime, held
):
    """A worker ran in workspace A, its Bot was rebound to B, and it never moved into B.

    Its recorded worktree facts still name A, so deleting the Bot removes its clean
    worktree there too, after moving its saved project to the checkout, as it does
    in B. A worker whose close moved its project and then crashed before the
    removal goes the same way. Another Bot's worktree in A always stays, and so does
    one a transcript's facts name for a folder outside this Bot's layout. An edit,
    an open session, a transcript that cannot be read, or the CLI (no slot map)
    keeps the worker's worktree in A, and an A gone from disk removes nothing there.
    Facts that name no usable path leave A alone and still let the deletion finish.
    The worker in B, whose facts name B, goes with the current workspace's sweep.
    """
    import shutil

    import kiro_crew.config.loader as loader
    import kiro_crew.history as history
    from kiro_crew.dashboard.handlers import agents as agents_mod

    edition_runtime(_PerWorker())
    ws_a, ws_b = str(tmp_path / "ws-a"), str(tmp_path / "ws-b")
    docs = os.path.join(repo, "docs")
    left = cw.ensure("atlas", ws_a, docs, worker="w1")
    others = cw.ensure("other", ws_a, docs, worker="w1")
    here = cw.ensure("atlas", ws_b, docs, worker="w2")
    scope, config = _scope_env(monkeypatch, ws_a)
    worker = {"agent": MATE_WORKER_AGENT, "created_by": "member-atlas"}
    checkout = os.path.join(os.path.realpath(repo), "docs")
    saved = checkout if held == "a crash after the move" else left.cwd
    log = _KeyedLog(
        {
            "dashboard:w1": {"project": saved, **worker},
            "dashboard:w2": {"project": here.cwd, **worker},
        },
        ("dashboard:w1",) if held == "an unreadable transcript" else (),
    )
    scope._record_worktree_facts(log, "dashboard:w1", config, "Atlas", "w1")
    if held == "facts naming another Bot's folder":
        log.meta["dashboard:w1"][scope._WT_FOLDER] = cw.worker_folder_for(
            "Atlas", config, "w1"
        ).replace(os.sep + "atlas" + os.sep, os.sep + "other" + os.sep)
    if held == "facts holding a NUL":
        log.meta["dashboard:w1"][scope._WT_WORKSPACE] = ws_a + "\0"
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: ws_b)  # the rebind
    scope._record_worktree_facts(log, "dashboard:w2", config, "Atlas", "w2")
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda _slug: False)
    monkeypatch.setattr(history, "ConversationLog", lambda: log)
    if held == "an edit":
        with open(os.path.join(left.cwd, "a.md"), "w", encoding="utf-8") as fh:
            fh.write("unsaved work\n")
    if held == "the old workspace gone":
        shutil.rmtree(ws_a)
    slots = {"w1": SimpleNamespace(key="w1")} if held == "an open session" else {}
    state = SimpleNamespace(_slots=slots, conversation_log=log)

    if held == "no gateway state":
        await agents_mod._remove_member_leftovers("Atlas", config, "", None, "cli")
    else:
        await agents_mod._remove_member_leftovers(
            "Atlas", config, "", None, "dashboard", state=state
        )

    meta = log.meta["dashboard:w1"]
    if held in ("nothing", "a crash after the move"):
        assert not os.path.exists(left.path)
        assert not os.path.exists(os.path.join(ws_a, "worktrees", "atlas"))
        assert meta["project"] == checkout and os.path.isdir(checkout)
    elif held == "the old workspace gone":
        assert meta["project"] == left.cwd and "worker_checkout_repo" not in meta
    else:
        assert os.path.isdir(left.cwd) and meta["project"] == left.cwd
    if held != "the old workspace gone":
        assert os.path.isdir(others.cwd)
    assert os.path.exists(here.path) == (held == "no gateway state")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "held", ["nothing", "the project still in A", "an edit in A", "an open session"]
)
async def test_bot_deletion_removes_the_folder_a_moved_worker_left_in_its_old_workspace(
    repo, tmp_path, monkeypatch, edition_runtime, held
):
    """A worker ran in workspace A, its Bot was rebound to B, and it moved into B.

    Its current facts name B, so A is recorded only among its prior roots, which
    its close would remove. An idle archive runs no close, so deleting the Bot
    removes the clean worktree in A as well as the one in B, after moving a saved
    project still in A to the checkout. An edit in A or an open session keeps A.
    """
    import kiro_crew.config.loader as loader
    import kiro_crew.history as history
    from kiro_crew.dashboard.handlers import agents as agents_mod

    edition_runtime(_PerWorker())
    ws_a, ws_b = str(tmp_path / "ws-a"), str(tmp_path / "ws-b")
    in_a = cw.ensure("atlas", ws_a, os.path.join(repo, "docs"), worker="w1")
    notes = _init(tmp_path / "shared" / "notes")
    scope, config = _scope_env(monkeypatch, ws_a)
    worker = {"agent": MATE_WORKER_AGENT, "created_by": "member-atlas"}
    log = _KeyedLog({"dashboard:w1": {"project": in_a.cwd, **worker}})
    scope._record_worktree_facts(log, "dashboard:w1", config, "Atlas", "w1")
    monkeypatch.setattr(loader, "workspace_dir_for", lambda _w: ws_b)  # the rebind
    in_b = cw.ensure("atlas", ws_b, notes, worker="w1")
    scope._record_worktree_facts(log, "dashboard:w1", config, "Atlas", "w1")  # the move
    assert [p["folder"] for p in scope._prior_roots(log.meta["dashboard:w1"])] == [
        cw._worker_dir(ws_a, "atlas", "w1")
    ]
    if held != "the project still in A":
        log.meta["dashboard:w1"]["project"] = in_b.cwd  # the slot's save after the move
    if held == "an edit in A":
        with open(os.path.join(in_a.cwd, "a.md"), "w", encoding="utf-8") as fh:
            fh.write("unsaved work\n")
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda _slug: False)
    monkeypatch.setattr(history, "ConversationLog", lambda: log)
    slots = {"w1": SimpleNamespace(key="w1")} if held == "an open session" else {}
    state = SimpleNamespace(_slots=slots, conversation_log=log)

    await agents_mod._remove_member_leftovers("Atlas", config, "", None, "dashboard", state=state)

    project = log.meta["dashboard:w1"]["project"]
    if held in ("nothing", "the project still in A"):
        assert not os.path.exists(in_a.path)
        assert not os.path.exists(os.path.join(ws_a, "worktrees", "atlas"))
        assert not os.path.exists(in_b.path)
        assert os.path.isdir(project)
    else:
        assert os.path.isdir(in_a.cwd)
    if held == "the project still in A":
        assert project == os.path.join(os.path.realpath(repo), "docs")
    assert os.path.exists(in_b.path) == (held == "an open session")


def test_a_left_worker_folder_reached_through_a_link_is_not_followed(
    repo, tmp_path, edition_runtime
):
    """A link where the Bot's worker folder sits in the old workspace removes nothing behind it."""
    from kiro_crew.dashboard import crewmate_worktree_scope as scope

    edition_runtime(_PerWorker())
    ws_a = str(tmp_path / "ws-a")
    target = cw.ensure("other", str(tmp_path / "ws-t"), os.path.join(repo, "docs"), worker="w1")
    workers = os.path.join(os.path.realpath(ws_a), cw.WORKTREES_DIR, "atlas", cw.WORKERS_DIR)
    os.makedirs(workers)
    os.symlink(os.path.dirname(os.path.dirname(target.path)), os.path.join(workers, "w1"))

    assert scope._remove_left_worker(ws_a, "atlas", "w1") == ([], [])
    assert os.path.isdir(target.cwd)

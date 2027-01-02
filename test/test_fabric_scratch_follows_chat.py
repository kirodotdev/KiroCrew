"""A chat's scratch files go with it to the process it is placed on (runtime fabric on).

On a shared engine every chat has a folder inside the process's one scratch directory.
After a gateway restart that directory belongs to several chats, so it is handed back to
none of them, and each chat got an empty folder in a fresh directory: the files it had
saved were on disk but nowhere it could look. A chat from before the fabric was on lost
sight of its own directory the same way when it joined a shared engine. Main keeps them,
because each chat resumes on a process of its own that mounts its directory.
"""

from __future__ import annotations

import errno
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import agent_scratch, agent_scratch_trees
from kiro_crew import agent_scratch_trees_fabric as trees_fabric
from kiro_crew import runtime_ownership
from kiro_crew import runtime_ownership_leases_fabric as leases_fabric
from kiro_crew import session_scratch_fabric as scratch
from kiro_crew.acp.types import ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.session_allocation_parts import scratch_ownership
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import default_timeout

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CHAT_A, CHAT_B = "dashboard:chat-1-a", "dashboard:chat-2-b"
#: The process group of an engine that has ended; ``_end`` answers for it.
_DEAD = 999_999_999


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, Path]:
    """The scratch directories of the engine before the restart and of the one after."""
    home = tmp_path / "crew"
    home.mkdir()
    monkeypatch.setattr(agent_scratch, "config_dir", lambda: home)
    return agent_scratch.allocate_scratch("old"), agent_scratch.allocate_scratch("new")


def _open(key: str, window: Path, backend: str = ACP_BACKEND_KAS) -> Path:
    folder = scratch.open_folder(key, window, backend)
    assert folder is not None
    return folder


def _restart() -> None:
    """A new gateway keeps the disk and nothing in memory."""
    scratch._FOLDERS.clear()
    scratch._EARLIER.clear()


@pytest.mark.asyncio
async def test_after_a_restart_each_chat_finds_its_own_files_again(windows) -> None:
    old, new = windows
    for key in (CHAT_A, CHAT_B):
        (_open(key, old) / "note.txt").write_text(key)
        assert agent_scratch_trees.record_tree(key, old)
    _restart()
    log = logging.getLogger("test")
    for key in (CHAT_A, CHAT_B):
        # Two chats recorded it, so the resume is not handed the directory.
        assert await scratch_ownership._recorded_tree_of_own_session_tree(key, log) is None
        folder = _open(key, new)
        assert folder.parent == new
        assert (folder / "note.txt").read_text() == key
    assert sorted(p.name for p in old.iterdir()) == [agent_scratch.OWNER_FILENAME]


def test_a_chat_moved_to_another_engine_brings_its_folder(windows) -> None:
    old, new = windows
    (_open(CHAT_A, old) / "run.log").write_text("mine")
    folder = _open(CHAT_A, new)
    assert (folder / "run.log").read_text() == "mine"
    # Opened again on the same engine, it is the same folder.
    assert _open(CHAT_A, new) == folder and (folder / "run.log").exists()


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_CODEX])
def test_a_moved_chat_is_told_its_own_new_folder_and_where_its_files_are(windows, backend) -> None:
    """The engine's directory is not what ``$KIROCREW_SCRATCH`` says in a chat that has a
    folder in it. A chat of another harness has none, and gets main's line."""
    from kiro_crew.context_assembly import scratch_moved
    from kiro_crew.session_allocation_parts.scratch_cwd import _note_moved_scratch

    old, new = windows
    if backend == ACP_BACKEND_KAS:
        (_open(CHAT_A, old) / "run.log").write_text("mine")
    told = scratch.open_folder(CHAT_A, new, backend) or new
    _note_moved_scratch(CHAT_A, old, SimpleNamespace(work_scratch_dir=new))
    line = scratch_moved.turn_block(CHAT_A)
    assert line.startswith(
        f"{scratch_moved.SCRATCH_MOVED_HEADER} $KIROCREW_SCRATCH is now {told}. "
    )
    assert line.endswith("\n\n") and str(old) in line
    assert (scratch._FILES_CAME in line) == (backend == ACP_BACKEND_KAS)
    assert (told == new) == (backend == ACP_BACKEND_CODEX)


def test_a_chat_from_before_the_fabric_brings_its_files_and_not_the_processs(windows) -> None:
    old, new = windows
    (old / "clone").mkdir()
    (old / "clone" / "a.txt").write_text("a")
    (old / "note.txt").write_text("mine")
    (old / agent_scratch.KIRO_CLI_LOG_SUBDIR).mkdir()
    scratch.note_earlier(CHAT_A, old, alone=True)
    folder = _open(CHAT_A, new)
    assert sorted(p.name for p in folder.iterdir()) == ["clone", "note.txt"]
    assert (folder / "clone" / "a.txt").read_text() == "a"
    kept = {p.name for p in old.iterdir()}
    assert kept == {agent_scratch.OWNER_FILENAME, agent_scratch.KIRO_CLI_LOG_SUBDIR}


def test_loose_files_of_a_directory_several_chats_had_go_to_nobody(windows) -> None:
    old, new = windows
    (old / "note.txt").write_text("whose?")
    scratch.note_earlier(CHAT_A, old, alone=False)
    assert list(_open(CHAT_A, new).iterdir()) == []
    assert (old / "note.txt").exists()


def test_a_sub_agent_never_takes_its_chats_folder_away(windows) -> None:
    old, new = windows
    (_open(CHAT_A, old) / "run.log").write_text("mine")
    scratch.follow_parent("subagent:one", CHAT_A)
    scratch.open_folder("subagent:one", new, ACP_BACKEND_KAS)
    assert (scratch._folder(old, CHAT_A) / "run.log").read_text() == "mine"


def test_a_chat_with_a_sub_agent_leaves_the_folder_the_child_works_in(windows) -> None:
    old, new = windows
    (_open(CHAT_A, old) / "brief.md").write_text("for the child")
    scratch.follow_parent("subagent:one", CHAT_A)
    _open(CHAT_A, new)
    assert (scratch._folder(old, CHAT_A) / "brief.md").read_text() == "for the child"


def test_another_harness_moves_nothing(windows) -> None:
    old, new = windows
    (old / "note.txt").write_text("mine")
    scratch.note_earlier(CHAT_A, old, alone=True)
    assert scratch.open_folder(CHAT_A, new, ACP_BACKEND_CODEX) is None
    assert (old / "note.txt").exists()


@pytest.mark.parametrize("planted", ["source", "target"])
def test_a_planted_link_is_never_followed(windows, tmp_path: Path, planted: str) -> None:
    old, new = windows
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("s")
    window = old if planted == "source" else new
    make_dir_link(scratch._folder(window, CHAT_A), outside)
    if planted == "target":
        scratch._folder(old, CHAT_A).mkdir()
    scratch.note_earlier(CHAT_A, old, alone=False)
    folder = scratch.open_folder(CHAT_A, new, ACP_BACKEND_KAS)
    assert folder is None or list(folder.iterdir()) == []
    assert [p.name for p in outside.iterdir()] == ["secret"]


def _end(tree: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The process *tree*'s marker names has ended."""
    assert agent_scratch.record_owner(tree, _DEAD) == "recorded"
    alive = agent_scratch._pgroup_alive
    monkeypatch.setattr(agent_scratch, "_pgroup_alive", lambda pid: pid != _DEAD and alive(pid))


@pytest.mark.asyncio
async def test_the_second_chat_finds_its_files_though_the_first_unbound_them_all(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two known session trees on one engine: the first resume unbinds both chats."""

    async def two_trees(owners: frozenset[str]) -> tuple[set[str], bool]:
        return set(owners), True

    monkeypatch.setattr(scratch_ownership, "_owner_roots", two_trees)
    monkeypatch.setattr(scratch_ownership, "_lineage_unavailable_reason", lambda: "")
    old, new = windows
    for key in (CHAT_A, CHAT_B):
        (_open(key, old) / "note.txt").write_text(key)
        assert agent_scratch_trees.record_tree(key, old)
    log = logging.getLogger("test")
    for key in (CHAT_A, CHAT_B):
        _restart()  # a restart between the two resumes loses nothing either
        assert await scratch_ownership._recorded_tree_of_own_session_tree(key, log) is None
        if key == CHAT_A:
            assert agent_scratch_trees.recorded_tree(CHAT_B) is None
        assert (_open(key, new) / "note.txt").read_text() == key


def test_a_finished_sub_agent_does_not_keep_the_chats_files_behind(windows, monkeypatch) -> None:
    old, new = windows
    (_open(CHAT_A, old) / "brief.md").write_text("mine")
    scratch.follow_parent("subagent:one", CHAT_A)
    _end(old, monkeypatch)
    assert (_open(CHAT_A, new) / "brief.md").read_text() == "mine"


def test_files_left_with_a_running_sub_agent_come_at_a_later_start(windows, monkeypatch) -> None:
    old, new = windows
    (_open(CHAT_A, old) / "run.log").write_text("first")
    scratch.follow_parent("subagent:one", CHAT_A)
    folder = _open(CHAT_A, new)
    assert list(folder.iterdir()) == []
    (folder / "run.log").write_text("second")
    _end(old, monkeypatch)
    _restart()
    assert _open(CHAT_A, new) == folder
    # Neither file replaced the other.
    assert (folder / "run.log").read_text() == "second"
    assert (folder / f"earlier-{old.name}" / "run.log").read_text() == "first"
    assert not (old / folder.name).exists()


def test_a_second_start_leaves_the_first_ones_folder_where_it_is(windows, monkeypatch) -> None:
    first, second = windows
    third = agent_scratch.allocate_scratch("third")
    folder = _open(CHAT_A, first)
    (folder / "note.txt").write_text("mine")
    table = leases_fabric.FabricRuntimeOwnership()
    monkeypatch.setattr(runtime_ownership, "table", lambda: table)
    engine = SimpleNamespace(pid=os.getpid(), is_alive=lambda: True)
    for runtime in (engine, SimpleNamespace(pid=os.getpid() + 1, is_alive=lambda: True)):
        entry = leases_fabric._Entry(runtime=runtime, key="k")
        entry.leases[f"lease-{runtime.pid}"] = CHAT_A
        table._entries.append(entry)
    loser = _open(CHAT_A, second)
    assert (folder / "note.txt").read_text() == "mine"
    # Each start's shell value is the one its session was sent.
    assert scratch.binding(CHAT_A, str(first)) == str(folder)
    assert scratch.binding(CHAT_A, str(second)) == str(loser)
    # Both starts have ended: the next one finds what either of them held.
    (loser / "late.txt").write_text("l")
    table._entries.clear()
    names = sorted(p.name for p in _open(CHAT_A, third).rglob("*.txt"))
    assert names == ["late.txt", "note.txt"]


def test_a_file_that_cannot_move_yet_comes_at_the_next_start(windows, monkeypatch) -> None:
    """The arm without descriptors, as on Windows, where an open file refuses its rename."""
    old, new = windows
    for name in ("a.txt", "held.txt", "z.txt"):
        (old / name).write_text(name)
    scratch.note_earlier(CHAT_A, old, alone=True)
    rename = scratch.rename_with_retry

    def refused(src: Path, dst: Path) -> None:
        if Path(src).name == "held.txt":
            raise PermissionError(errno.EACCES, "in use", str(src))
        rename(src, dst)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "supports_dir_fd", set())
        scoped.setattr(scratch, "rename_with_retry", refused)
        folder = _open(CHAT_A, new)
        assert sorted(p.name for p in folder.iterdir()) == ["a.txt", "z.txt"]
    _restart()
    assert (_open(CHAT_A, new) / f"earlier-{old.name}" / "held.txt").read_text() == "held.txt"
    assert not (old / "held.txt").exists()


def test_a_file_named_like_a_chats_folder_comes_along(windows) -> None:
    old, new = windows
    (old / "chat-notes.txt").write_text("mine")
    scratch._folder(old, CHAT_B).mkdir()
    scratch.note_earlier(CHAT_A, old, alone=True)
    assert [p.name for p in _open(CHAT_A, new).iterdir()] == ["chat-notes.txt"]
    assert scratch._folder(old, CHAT_B).is_dir()


@pytest.mark.parametrize("switch", ["1", "0"])
def test_the_record_of_a_chats_files_outlives_every_index_write(
    windows, monkeypatch, switch
) -> None:
    """A gateway with the fabric off writes the index too, and knows nothing of the record."""
    old, new = windows
    _open(CHAT_A, old)
    scratch.note_owners(old, frozenset({CHAT_A, CHAT_B}))
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", switch)
    kept = _record().read_bytes()
    assert agent_scratch_trees.record_tree(CHAT_B, new)
    assert agent_scratch_trees.abandon_tree(CHAT_B)
    assert _record().read_bytes() == kept
    assert set(trees_fabric.places_of(CHAT_A)) == {old.name}
    assert trees_fabric.places_of(CHAT_B) == {}
    assert agent_scratch_trees.recorded_tree(CHAT_A) is None  # it binds nobody


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["hibernated", "owed", "neither"])
async def test_the_sweep_keeps_the_directory_a_chat_comes_back_to(
    windows, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    old, _new = windows
    (_open(CHAT_A, old) / "note.txt").write_text("mine")
    assert agent_scratch_trees.record_tree(CHAT_A, old)
    if why != "hibernated":  # a bound directory is kept without the fabric's mark
        assert agent_scratch_trees.abandon_tree(CHAT_A)
    _end(old, monkeypatch)
    monkeypatch.setattr(agent_scratch.agent_scratch_users, "scratch_users", lambda *_a: {})
    now = scratch.time.time()
    if why == "owed":
        trees_fabric.set_places({(CHAT_A, old.name): trees_fabric.Place(owed_since=now)})
    # Past the wait main gives a bound directory, and an unbound one.
    idle = 2 * (agent_scratch._UNOWNED_IDLE_SECONDS if why == "hibernated" else 3600)
    for path in (*old.rglob("*"), old):
        os.utime(path, (now - idle, now - idle))
    state = SimpleNamespace(hibernated={CHAT_A: object()} if why == "hibernated" else {})
    sessions = SimpleNamespace(_cleanup_boundary=lambda: SimpleNamespace(state=state))
    await scratch.sweep_scratch(sessions)
    assert old.exists() is (why != "neither")


def _index() -> Path:
    return agent_scratch.scratch_root() / agent_scratch_trees.TREE_INDEX_FILENAME


def _record() -> Path:
    return trees_fabric._files_path()


def test_what_a_failed_write_wanted_is_added_to_the_record_not_put_in_its_place(windows) -> None:
    """The record cannot be read for one write: the other chat's owed move stays on it."""
    old, new = windows
    owed = trees_fabric.Place(owed_since=5.0)
    trees_fabric.set_places({(CHAT_B, old.name): owed})
    kept = _record().read_bytes()
    _record().write_bytes(b"{half")
    trees_fabric.set_places({(CHAT_A, old.name): trees_fabric.Place()})
    assert _record().read_bytes() == b"{half", "a record nobody could read was replaced"
    assert set(trees_fabric.places_of(CHAT_A)) == {old.name}
    _record().write_bytes(kept)
    assert trees_fabric.set_places({(CHAT_A, new.name): trees_fabric.Place()})
    trees_fabric._FILES_UNSAVED.clear()  # a restart: only what is on disk counts
    assert trees_fabric.places_of(CHAT_B) == {old.name: owed}
    assert set(trees_fabric.places_of(CHAT_A)) == {old.name, new.name}


def test_no_record_of_an_owed_move_is_dropped_for_size(windows, monkeypatch) -> None:
    old, _new = windows
    owed = trees_fabric.Place(owed_since=5.0)
    trees_fabric.set_places({(CHAT_A, old.name): owed})
    monkeypatch.setattr(trees_fabric, "_FILES_MAX_BYTES", _record().stat().st_size + 20)
    assert not trees_fabric.set_places({(CHAT_B, old.name): owed})
    assert trees_fabric.places_of(CHAT_B) == {old.name: owed}, "this process remembers it"
    trees_fabric._FILES_UNSAVED.clear()
    assert trees_fabric.places_of(CHAT_A) == {old.name: owed}


@pytest.mark.asyncio
@pytest.mark.parametrize("path", [_index, _record])
async def test_no_sweep_runs_while_a_record_cannot_be_read(windows, monkeypatch, path) -> None:
    swept: list[int] = []
    monkeypatch.setattr(agent_scratch, "sweep_dead_scratch", lambda: swept.append(1))
    path().parent.mkdir(exist_ok=True)
    path().write_bytes(b"{half")
    with pytest.raises(OSError):
        await scratch.sweep_scratch(None)
    assert swept == []
    path().unlink()
    await scratch.sweep_scratch(None)
    assert swept == [1]


@pytest.mark.asyncio
async def test_a_chat_on_its_old_directory_finds_its_files_after_sharing_it(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From before the fabric: it stays on the directory, another chat joins, then a restart."""

    async def two_trees(owners: frozenset[str]) -> tuple[set[str], bool]:
        return set(owners), True

    monkeypatch.setattr(scratch_ownership, "_owner_roots", two_trees)
    monkeypatch.setattr(scratch_ownership, "_lineage_unavailable_reason", lambda: "")
    old, new = windows
    (old / "report.csv").write_text("mine")
    assert scratch.open_folder(CHAT_A, old, ACP_BACKEND_KAS, recorded=True) is None
    _open(CHAT_B, old)
    for key in (CHAT_A, CHAT_B):
        assert agent_scratch_trees.record_tree(key, old)
    _restart()
    log = logging.getLogger("test")
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT_A, log) is None
    assert (_open(CHAT_A, new) / "report.csv").read_text() == "mine"
    assert scratch._folder(old, CHAT_B).is_dir()


@pytest.mark.parametrize("name", ["report.csv", "r" * 250])
def test_a_name_the_folder_already_has_is_never_replaced(windows, monkeypatch, name) -> None:
    """Whatever the host counts as the same name, and however long the name is."""
    old, new = windows
    for window, text in ((old, "old"), (new, "new")):
        scratch._folder(window, CHAT_A).mkdir()
        (scratch._folder(window, CHAT_A) / name).write_text(text)
    scratch.note_owners(old, frozenset({CHAT_A}))
    folder = _open(CHAT_A, new)
    assert (folder / name).read_text() == "new"
    assert (folder / f"earlier-{old.name}" / name).read_text() == "old"
    # Another round of the same directory takes the next free name.
    scratch._folder(old, CHAT_A).mkdir()
    (scratch._folder(old, CHAT_A) / name).write_text("later")
    scratch.note_owners(old, frozenset({CHAT_A}))
    assert (_open(CHAT_A, new) / f"earlier-{old.name}-2" / name).read_text() == "later"


def _unwritable(monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "no space left")

    monkeypatch.setattr(agent_scratch_trees, "atomic_write", full)


def test_nothing_moves_while_the_record_cannot_be_written(windows, monkeypatch) -> None:
    """Moved first, a gateway that stopped then would look for the files where they were."""
    old, new = windows
    (_open(CHAT_A, old) / "note.txt").write_text("mine")
    with monkeypatch.context() as scoped:
        _unwritable(scoped)
        assert list(_open(CHAT_A, new).iterdir()) == []
    assert (scratch._folder(old, CHAT_A) / "note.txt").read_text() == "mine"
    assert (_open(CHAT_A, new) / "note.txt").read_text() == "mine"


def test_a_directory_the_host_cannot_stat_keeps_its_record(windows, monkeypatch) -> None:
    old, new = windows
    trees_fabric.set_places({(CHAT_A, old.name): trees_fabric.Place(owed_since=5.0)})
    lstat = os.lstat

    def flaky(path, *args, **kwargs):
        if Path(path) == old:
            raise OSError(errno.EIO, "input/output error")
        return lstat(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(os, "lstat", flaky)
        assert trees_fabric.set_places({(CHAT_B, new.name): trees_fabric.Place()})
    assert set(trees_fabric.places_of(CHAT_A)) == {old.name}
    # One that is gone does go, at the next write.
    (old / agent_scratch.OWNER_FILENAME).unlink()
    old.rmdir()
    assert trees_fabric.set_places({(CHAT_B, new.name): trees_fabric.Place(owed_since=5.0)})
    assert trees_fabric.places_of(CHAT_A) == {}


def test_a_record_naming_a_place_outside_the_scratch_root_moves_nothing(windows, tmp_path) -> None:
    _old, new = windows
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("k")
    _record().parent.mkdir(exist_ok=True)
    names = {str(outside): [True, 0.0], "../../outside": [True, 0.0]}
    _record().write_text(json.dumps({CHAT_A: names}))
    assert list(_open(CHAT_A, new).iterdir()) == []
    assert (outside / "keep.txt").exists()


def test_a_chat_back_on_the_directory_it_works_in_itself_gets_its_later_files(windows) -> None:
    """From before the fabric: on its directory, then on another engine, then back."""
    first, second = windows
    assert scratch.open_folder(CHAT_A, first, ACP_BACKEND_KAS, recorded=True) is None
    (first / "run.log").write_text("first")
    folder = scratch._folder(second, CHAT_A)
    folder.mkdir()
    (folder / "run.log").write_text("second")
    scratch.note_owners(second, frozenset({CHAT_A}))
    assert scratch.open_folder(CHAT_A, first, ACP_BACKEND_KAS) is None
    assert (first / "run.log").read_text() == "first"
    assert (first / f"earlier-{second.name}" / "run.log").read_text() == "second"
    assert not folder.exists()


def test_a_users_file_with_a_chat_folders_name_comes_along(windows) -> None:
    old, new = windows
    (old / "chat-0123456789ab").write_text("mine")
    (old / "chat-ba9876543210").touch()  # what a chat that works in *old* itself leaves
    scratch.note_earlier(CHAT_A, old, alone=True)
    assert [p.name for p in _open(CHAT_A, new).iterdir()] == ["chat-0123456789ab"]
    assert (old / "chat-ba9876543210").exists()


def _git(cwd: Path, *args: str) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    done = subprocess.run(
        ["git", *who, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
@pytest.mark.parametrize("repo_moves", [False, True], ids=["repo-elsewhere", "both-inside"])
def test_a_git_worktree_comes_along(windows, tmp_path, repo_moves) -> None:
    """With its repository in the folder too, git's own repair is one command away."""
    old, new = windows
    source = _open(CHAT_A, old)
    repo = (source if repo_moves else tmp_path) / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    (repo / "a.txt").write_text("a")
    _git(repo, "add", "a.txt")
    _git(repo, "commit", "-q", "-m", "one")
    _git(repo, "worktree", "add", "-q", "--detach", str(source / "wt"))
    (source / "wt" / "a.txt").write_text("not committed")
    folder = _open(CHAT_A, new)
    if repo_moves:
        _git(folder / "repo", "worktree", "repair", str(folder / "wt"))
    assert _git(folder / "wt", "status", "--porcelain").strip() == "M a.txt"
    assert (folder / "wt" / "a.txt").read_text() == "not committed"


@pytest.mark.asyncio
async def test_no_binding_is_retired_before_every_owners_folder_is_recorded(
    windows, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def two_trees(owners: frozenset[str]) -> tuple[set[str], bool]:
        return set(owners), True

    monkeypatch.setattr(scratch_ownership, "_owner_roots", two_trees)
    monkeypatch.setattr(scratch_ownership, "_lineage_unavailable_reason", lambda: "")
    old, new = windows
    for key in (CHAT_A, CHAT_B):
        (_open(key, old) / "note.txt").write_text(key)
        assert agent_scratch_trees.record_tree(key, old)
    _restart()
    log = logging.getLogger("test")
    with monkeypatch.context() as scoped:
        scoped.setattr(trees_fabric, "_FILES_MAX_BYTES", 0)
        assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT_A, log) is None
    assert agent_scratch_trees.recorded_tree(CHAT_B) == old
    _restart()
    trees_fabric._FILES_UNSAVED.clear()
    assert await scratch_ownership._recorded_tree_of_own_session_tree(CHAT_B, log) is None
    assert (_open(CHAT_B, new) / "note.txt").read_text() == CHAT_B


def test_what_waits_to_be_written_is_added_to_never_replaced(windows, monkeypatch) -> None:
    old, _new = windows
    with monkeypatch.context() as scoped:
        _unwritable(scoped)
        first = trees_fabric.Place(loose=True, owed_since=5.0)
        assert not trees_fabric.set_places({(CHAT_A, old.name): first})
        assert not scratch.note_owners(old, frozenset({CHAT_B}))
        assert not trees_fabric.set_places({(CHAT_A, old.name): trees_fabric.Place()})
    # Nobody has a folder there, yet what waits is written first.
    assert scratch.note_owners(old, frozenset({CHAT_B}))
    trees_fabric._FILES_UNSAVED.clear()
    assert trees_fabric.places_of(CHAT_A) == {old.name: first}


@pytest.mark.parametrize("without_descriptors", [False, True])
def test_a_link_in_place_of_the_old_folder_is_not_emptied(
    windows, tmp_path, monkeypatch, without_descriptors
) -> None:
    """Without descriptors, as on Windows, nothing but the look before stops at a junction."""
    old, new = windows
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("k")
    make_dir_link(scratch._folder(old, CHAT_A), outside)
    scratch.note_owners(old, frozenset({CHAT_A}))
    if without_descriptors:
        monkeypatch.setattr(os, "supports_dir_fd", set())
    assert list(_open(CHAT_A, new).iterdir()) == []
    assert (outside / "keep.txt").exists()
    assert trees_fabric.places_of(CHAT_A)[old.name].owed_since > 0


@pytest.mark.parametrize("loose", [False, True])
def test_a_program_that_outlived_its_engine_keeps_the_files_it_works_on(
    windows, monkeypatch, caplog, loose
) -> None:
    old, new = windows
    source = old if loose else _open(CHAT_A, old)
    (source / "run.log").write_text("mine")
    if loose:
        scratch.note_earlier(CHAT_A, old, alone=True)
    _end(old, monkeypatch)
    asked: list[tuple[Path, object]] = []

    def users(root: Path, keys: object) -> dict[str, int]:
        asked.append((root, keys))
        return {source.name: 1} if len(asked) == 1 else {}

    monkeypatch.setattr(agent_scratch.agent_scratch_users, "scratch_users", users)
    assert list(_open(CHAT_A, new).iterdir()) == []
    assert (source / "run.log").exists()
    assert (_open(CHAT_A, new) / "run.log").read_text() == "mine"
    assert asked == [(source.parent, agent_scratch.SCRATCH_ENV_KEYS)] * 2
    # It is what happens after most engine deaths, so it is no warning and no traceback.
    ours = [r for r in caplog.records if r.name == scratch.logger.name]
    assert [r for r in ours if r.levelno >= logging.WARNING] == []


def test_off_nothing_is_noted(windows, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    old, _new = windows
    assert agent_scratch_trees.record_tree(CHAT_A, old)
    log = logging.getLogger("test")
    asyncio.run(scratch_ownership._recorded_tree_of_own_session_tree(CHAT_A, log))
    assert not scratch._EARLIER

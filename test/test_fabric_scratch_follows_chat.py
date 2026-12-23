"""A chat's scratch files go with it to the process it is placed on (runtime fabric on).

On a shared engine every chat has a folder inside the process's one scratch directory.
After a gateway restart that directory belongs to several chats, so it is handed back to
none of them, and each chat got an empty folder in a fresh directory: the files it had
saved were on disk but nowhere it could look. A chat from before the fabric was on lost
sight of its own directory the same way when it joined a shared engine. Main keeps them,
because each chat resumes on a process of its own that mounts its directory.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from kiro_crew import agent_scratch, agent_scratch_trees
from kiro_crew import session_scratch_fabric as scratch
from kiro_crew.acp.types import ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.session_allocation_parts import scratch_ownership

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

CHAT_A, CHAT_B = "dashboard:chat-1-a", "dashboard:chat-2-b"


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


@pytest.mark.skipif(os.name == "nt", reason="needs a symlink")
@pytest.mark.parametrize("planted", ["source", "target"])
def test_a_planted_link_is_never_followed(windows, tmp_path: Path, planted: str) -> None:
    old, new = windows
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret").write_text("s")
    window = old if planted == "source" else new
    scratch._folder(window, CHAT_A).symlink_to(outside)
    if planted == "target":
        scratch._folder(old, CHAT_A).mkdir()
    scratch.note_earlier(CHAT_A, old, alone=False)
    folder = scratch.open_folder(CHAT_A, new, ACP_BACKEND_KAS)
    assert folder is None or list(folder.iterdir()) == []
    assert [p.name for p in outside.iterdir()] == ["secret"]


def test_off_nothing_is_noted(windows, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC")
    old, _new = windows
    assert agent_scratch_trees.record_tree(CHAT_A, old)
    log = logging.getLogger("test")
    asyncio.run(scratch_ownership._recorded_tree_of_own_session_tree(CHAT_A, log))
    assert not scratch._EARLIER

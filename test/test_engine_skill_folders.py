"""A replaced skill folder sends the next chat to a new KAS engine; nothing else about it does.

A KAS engine reads the skill folders once for all its sessions and follows them with a
watcher that loses a folder deleted and made again at the same path. So the placement
remembers which folder each engine read (``engine_skill_folders_fabric``) and closes an
engine to joins once another one stands there. Its chats keep it.
"""

from __future__ import annotations

import asyncio
import itertools
import shutil
from pathlib import Path

import pytest
from chat_runtime_sharing_helpers import (
    PlacementGateway,
    SessionPlacementProvider,
    _PlacementProvider,
    make_placement,
)

import kiro_crew.runtime_ownership as ro
from kiro_crew import engine_skill_folders_fabric as skill_folders
from kiro_crew.acp.chat_runtime_sharing import set_share_tree_placement_reader
from kiro_crew.providers import chat_share_fabric

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_NUMBERS = itertools.count(1)


@pytest.fixture
def places(tmp_path, monkeypatch) -> dict[str, Path]:
    """The four folders KAS reads skills from, for a chat in ``tmp_path/work``. None exists."""
    home, work = tmp_path / "home", tmp_path / "work"
    home.mkdir()
    work.mkdir()
    monkeypatch.setattr(skill_folders, "kiro_home", lambda: home / ".kiro")
    monkeypatch.setattr(skill_folders.Path, "home", lambda: home)
    set_share_tree_placement_reader(lambda key: (key, True))
    ro._reset_for_tests()
    yield {
        "kiro home": home / ".kiro" / "skills",
        "agents home": home / ".agents" / "skills",
        "kiro folder": work / ".kiro" / "skills",
        "agents folder": work / ".agents" / "skills",
    }
    ro._reset_for_tests()
    set_share_tree_placement_reader(None)


def _replace(folder: Path) -> None:
    """Another folder at the same path. The new one is made while the old one still exists,
    so no filesystem can hand it the old one's number."""
    fresh = folder.with_name("fresh")
    fresh.mkdir()
    shutil.rmtree(folder)
    fresh.rename(folder)  # rename-ok: a new folder in this test's own tree


async def _chat(work_dir: Path):
    number = next(_NUMBERS)
    gateway = PlacementGateway(str(work_dir))
    return await gateway.start(f"dashboard:chat-{number}-{1790000000 + number}")


@pytest.mark.parametrize("place", ["kiro home", "agents home", "kiro folder", "agents folder"])
def test_a_replaced_folder_sends_the_next_chat_to_a_new_engine(places, tmp_path, place):
    places[place].mkdir(parents=True)

    async def scenario():
        first, old = await _chat(tmp_path / "work")
        _replace(places[place])
        second, new = await _chat(tmp_path / "work")
        assert new is not old and not second.joined
        assert old.is_alive(), "the chat on it keeps its engine"
        assert ro.table().leases_on_runtime(old) == 1
        third, again = await _chat(tmp_path / "work")
        assert again is new and third.joined, "one new engine for one replaced folder"

    asyncio.run(scenario())


def test_a_folder_replaced_while_the_start_is_prepared_counts(places, tmp_path, monkeypatch):
    places["kiro home"].mkdir(parents=True)
    monkeypatch.setattr(chat_share_fabric, "_READING_HOLDS_SECS", 0)  # that took longer

    async def scenario():
        _, old = await _chat(tmp_path / "work")
        gateway = PlacementGateway(str(tmp_path / "work"))
        share = await gateway.resolve(SessionPlacementProvider("dashboard:chat-0-1790000000"))
        _replace(places["kiro home"])
        assert await gateway.place(share) is not old

    asyncio.run(scenario())


def test_a_chat_opened_while_the_folder_is_away_does_not_join_the_engine_that_read_it(
    places, tmp_path
):
    folder = places["kiro home"]
    folder.mkdir(parents=True)

    async def scenario():
        _, old = await _chat(tmp_path / "work")
        aside = folder.with_name("aside")
        folder.rename(aside)  # rename-ok: a folder in this test's own tree
        _, without = await _chat(tmp_path / "work")
        assert without is not old, "the old engine does not see the folder that is put back"
        folder.mkdir()
        back, same = await _chat(tmp_path / "work")
        assert same is without and back.joined, "an engine sees a folder that appears"

    asyncio.run(scenario())


def test_the_same_folders_and_new_skills_in_them_keep_the_engine(places, tmp_path):
    for folder in places.values():
        folder.mkdir(parents=True)

    async def scenario():
        _, engine = await _chat(tmp_path / "work")
        for folder in places.values():
            (folder / "added").mkdir()
            (folder / "added" / "SKILL.md").write_text("---\nname: added\n---\n", encoding="utf-8")
        joined, same = await _chat(tmp_path / "work")
        assert same is engine and joined.joined

    asyncio.run(scenario())


def test_a_folder_made_after_the_engine_started_keeps_it_until_that_one_is_replaced(
    places, tmp_path
):
    folder = places["agents home"]

    async def scenario():
        _, engine = await _chat(tmp_path / "work")
        folder.mkdir(parents=True)
        _, same = await _chat(tmp_path / "work")
        assert same is engine, "the engine sees a folder that appears"
        _replace(folder)
        _, new = await _chat(tmp_path / "work")
        assert new is not engine

    asyncio.run(scenario())


def test_another_chats_folder_does_not_matter(places, tmp_path):
    other = tmp_path / "other"
    theirs = other / ".agents" / "skills"
    theirs.mkdir(parents=True)

    async def scenario():
        _, engine = await _chat(tmp_path / "work")
        await _chat(other)
        _replace(theirs)
        joined, same = await _chat(tmp_path / "work")
        assert same is engine and joined.joined

    asyncio.run(scenario())


def test_a_harness_without_the_one_list_reads_no_folder(places, tmp_path, monkeypatch):
    monkeypatch.setattr(
        skill_folders, "read_skill_folders", lambda _work: pytest.fail("read for kiro-cli")
    )
    share = make_placement(provider=_PlacementProvider())
    assert asyncio.run(share._leave_replaced_skills(ro.table())) == {}


def test_a_folder_that_got_the_deleted_ones_number_is_another_folder(places, monkeypatch):
    """ext4 hands a new folder the number of the one just deleted; its creation time differs."""
    folder = places["kiro home"]
    folder.mkdir(parents=True)
    born = [100.0]
    monkeypatch.setattr(skill_folders, "birth_time", lambda _info, path: born[0])
    engine = skill_folders.SkillFolders()
    engine.note(skill_folders.read_skill_folders("/w"))
    assert not engine.replaced(skill_folders.read_skill_folders("/w"))
    born[0] = 101.0
    assert engine.replaced(skill_folders.read_skill_folders("/w"))


def test_a_link_to_another_folder_is_another_folder(places, tmp_path):
    folder = places["kiro home"]
    folder.parent.mkdir(parents=True)
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir()
    two.mkdir()
    try:
        folder.symlink_to(one, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")
    engine = skill_folders.SkillFolders()
    engine.note(skill_folders.read_skill_folders("/w"))
    folder.unlink()
    folder.symlink_to(one, target_is_directory=True)
    assert not engine.replaced(skill_folders.read_skill_folders("/w")), "the same folder"
    folder.unlink()
    folder.symlink_to(two, target_is_directory=True)
    assert engine.replaced(skill_folders.read_skill_folders("/w"))

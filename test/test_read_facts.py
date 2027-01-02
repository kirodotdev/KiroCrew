"""``dashboard.read_facts``: what one build read, and whether all of it still holds."""

from __future__ import annotations

import contextlib
import os
from pathlib import Path

import pytest

from conftest import make_dir_link
from kiro_crew.dashboard import read_facts
from kiro_crew.dashboard.read_facts import ReadFacts
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import wait_until

#: A modification time no write in a test can give a file again.
OLD_NS = 1_700_000_000_000_000_000


@pytest.fixture(autouse=True)
def _files_made_here_count_as_settled(_floor_monkeypatch):
    """A file a test just made is as good as an old one; one test puts the window back."""
    _floor_monkeypatch.setattr(read_facts, "SETTLE_NS", 0)


def _old(*paths: Path) -> None:
    """Give each path an old modification time, so any later write moves its stamp."""
    for path in paths:
        if path.is_symlink() and os.utime not in os.supports_follow_symlinks:
            continue
        follow = not path.is_symlink()
        os.utime(path, ns=(OLD_NS, OLD_NS), follow_symlinks=follow)


def _tree(tmp_path: Path) -> Path:
    """One folder holding one file, both with an old modification time."""
    folder = tmp_path / "skills"
    folder.mkdir()
    (folder / "SKILL.md").write_text("aaaa", encoding="utf-8")
    _old(folder / "SKILL.md", folder)
    return folder


def _step(facts: ReadFacts, path: Path) -> None:
    """Note one resolution step, as the resolver does after its ``lstat``."""
    try:
        seen: os.stat_result | OSError = os.lstat(path)
    except OSError as exc:
        seen = exc
    facts.component(str(path.parent), str(path), seen)


def _sealed(facts: ReadFacts) -> ReadFacts:
    facts.seal()
    return facts


def test_facts_hold_while_nothing_changed(tmp_path):
    folder = _tree(tmp_path)
    counter = [3]
    facts = ReadFacts()
    facts.names(str(folder))
    for _ in range(2):  # a second look that agrees is no question of its own
        facts.stat(str(folder / "SKILL.md"))
        with pytest.raises(FileNotFoundError):
            facts.stat(str(folder / "gone.md"))
        _step(facts, tmp_path / "other")
    facts.value(lambda: ["a", "b"], ["a", "b"])
    facts.live(lambda: counter[0], 3)
    facts.seal()

    assert facts.provable
    assert facts.count() == 5
    assert facts.hold_live()
    assert facts.hold()
    assert facts.hold(), "asking is not a change"


def _same_size_edit(path: Path) -> None:
    path.write_text("bbbb", encoding="utf-8")


def _delete(path: Path) -> None:
    path.unlink()


def _replace(path: Path) -> None:
    fresh = path.with_name("fresh")
    fresh.write_text("aaaa", encoding="utf-8")
    _old(fresh)
    os.replace(fresh, path)  # rename-ok: the test swap


@pytest.mark.parametrize("change", [_same_size_edit, _delete, _replace])
def test_a_file_that_changed_is_found(tmp_path, change):
    skill = _tree(tmp_path) / "SKILL.md"
    facts = ReadFacts()
    facts.stat(str(skill))
    assert _sealed(facts).hold()
    change(skill)
    assert not facts.hold()


@pytest.mark.skipif(
    os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0), reason="POSIX modes"
)
def test_a_permission_change_is_found_both_ways(tmp_path):
    folder = _tree(tmp_path)
    open_facts = ReadFacts()
    open_facts.stat(str(folder / "SKILL.md"))
    assert _sealed(open_facts).hold()
    folder.chmod(0)
    try:
        assert not open_facts.hold(), "a folder that closed"
        closed_facts = ReadFacts()
        with pytest.raises(PermissionError):
            closed_facts.stat(str(folder / "SKILL.md"))
        assert _sealed(closed_facts).hold()
    finally:
        folder.chmod(0o755)
    assert not closed_facts.hold(), "a folder that opened"


def _add(folder: Path) -> None:
    (folder / "new.md").write_text("", encoding="utf-8")


def _drop_the_folder(folder: Path) -> None:
    (folder / "SKILL.md").unlink()
    folder.rmdir()


@pytest.mark.parametrize("change", [_add, _drop_the_folder])
def test_a_folder_whose_names_changed_is_found(tmp_path, change):
    folder = _tree(tmp_path)
    facts = ReadFacts()
    facts.names(str(folder))
    assert _sealed(facts).hold()
    change(folder)
    assert not facts.hold()


def test_something_missing_that_appears_is_found(tmp_path):
    facts = ReadFacts()
    facts.names(str(tmp_path / "later"))
    assert _sealed(facts).hold()
    (tmp_path / "later").mkdir()
    assert not facts.hold()


def test_a_step_sees_a_link_that_points_elsewhere(tmp_path):
    (tmp_path / "one").mkdir()
    (tmp_path / "two").mkdir()
    link = tmp_path / "root" / "link"
    link.parent.mkdir()
    make_dir_link(link, tmp_path / "one")
    _old(link)
    facts = ReadFacts()
    _step(facts, link)
    assert _sealed(facts).hold()
    (tmp_path / "one" / "file").write_text("", encoding="utf-8")
    assert facts.hold(), "what the target holds is no step of the path"
    os.rmdir(link) if os.name == "nt" else link.unlink()
    make_dir_link(link, tmp_path / "two")
    assert not facts.hold()


def test_a_step_through_a_folder_ignores_what_the_folder_holds(tmp_path):
    folder = _tree(tmp_path)
    facts = ReadFacts()
    _step(facts, folder)
    _step(facts, tmp_path / "missing")
    facts.seal()
    _add(folder)
    assert facts.hold()
    (tmp_path / "missing").mkdir()
    assert not facts.hold()


def test_a_file_noted_by_stat_needs_no_step(tmp_path):
    """Its own change time moves when its name is taken away, so one question covers both."""
    folder = _tree(tmp_path)
    facts = ReadFacts()
    facts.stat(str(folder / "SKILL.md"))
    _step(facts, folder / "SKILL.md")
    assert _sealed(facts).count() == 1
    (folder / "SKILL.md").rename(folder / "moved.md")  # rename-ok: the test swap
    (folder / "SKILL.md").write_text("aaaa", encoding="utf-8")
    _old(folder / "SKILL.md")
    assert not facts.hold()


def test_many_steps_through_one_folder_become_one_question(tmp_path):
    folder = tmp_path / "many"
    folder.mkdir()
    children = [folder / f"s{index:03d}" for index in range(100)]
    for child in children:
        child.mkdir()
    _old(*children, folder)
    facts = ReadFacts()
    for child in children:
        _step(facts, child)
    assert _sealed(facts).hold()
    assert facts.count() == read_facts._CHILDREN_BEFORE_FOLDER + 1
    children[-1].rename(folder / "renamed")  # rename-ok: the test swap
    assert not facts.hold(), "a child after the last one noted by itself"


def test_a_change_while_the_build_runs_is_found(tmp_path):
    folder = _tree(tmp_path)
    facts = ReadFacts()
    facts.names(str(folder))
    _add(folder)  # after the note, before the listing the build takes
    assert sorted(os.listdir(folder)) == ["SKILL.md", "new.md"]
    assert not _sealed(facts).hold()


def _look_at_both_files(facts: ReadFacts, folder: Path) -> None:
    for name in ("SKILL.md", "new.md"):
        with contextlib.suppress(FileNotFoundError):
            facts.stat(str(folder / name))


def _look_at_the_step(facts: ReadFacts, folder: Path) -> None:
    _step(facts, folder / "new.md")


@pytest.mark.parametrize(
    ("look", "change"),
    [
        (_look_at_both_files, _add),
        (_look_at_both_files, lambda folder: _delete(folder / "SKILL.md")),
        (_look_at_the_step, _add),
    ],
)
def test_two_looks_that_differ_prove_nothing(tmp_path, look, change):
    """The build may have used the first answer for one row and the second for another."""
    folder = _tree(tmp_path)
    facts = ReadFacts()
    look(facts, folder)
    change(folder)
    look(facts, folder)
    facts.seal()
    assert not facts.provable
    assert not facts.hold()


def test_a_young_file_or_folder_proves_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(read_facts, "SETTLE_NS", 2_000_000_000)
    folder = _tree(tmp_path)
    for note in (
        lambda facts: facts.stat(str(folder / "SKILL.md")),
        lambda facts: facts.names(str(folder)),
    ):
        facts = ReadFacts()
        note(facts)
        facts.seal()
        assert not facts.provable
        assert not facts.hold()


def test_values_and_live_readings_are_compared_by_value():
    values = {"globs": ["a"]}
    count = [1]

    def noted() -> ReadFacts:
        facts = ReadFacts()
        facts.value(lambda: list(values["globs"]), list(values["globs"]))
        facts.live(lambda: count[0], count[0])
        return _sealed(facts)

    facts = noted()
    assert facts.hold() and facts.hold_live()
    values["globs"].append("b")
    assert facts.hold_live(), "a live check asks no blocking question"
    assert not facts.hold()
    facts = noted()
    count[0] = 2
    assert facts.hold(), "a blocking check asks no live question"
    assert not facts.hold_live()


def test_facts_found_changed_are_not_asked_again():
    """An answer that used the part asks, drops its own, and then asks for the part's answer."""
    asked: list[str] = []
    now = {"value": 1, "live": 1}

    def noted(**notes: str) -> ReadFacts:
        facts = ReadFacts()
        for kind, name in notes.items():

            def ask(name: str = name) -> int:
                asked.append(name)
                return now[name]

            getattr(facts, kind)(ask, 1)
        return _sealed(facts)

    for kind, check in (("value", ReadFacts.hold), ("live", ReadFacts.hold_live)):
        part = noted(**{kind: kind})
        whole = ReadFacts()
        whole.include(part)
        _sealed(whole)
        now[kind] = 2
        assert not check(whole)
        now[kind] = 1
        asked.clear()
        for facts in (part, whole):
            assert not facts.hold() and not facts.hold_live() and not facts.provable
        assert not asked


@pytest.mark.asyncio
async def test_an_awaited_reading_is_compared_by_value_in_every_part():
    packages = [{"key": "a"}]

    async def listed():
        return [dict(row) for row in packages]

    part = ReadFacts()
    part.awaited(listed, await listed())
    whole = ReadFacts()
    whole.include(_sealed(part))
    assert await _sealed(whole).hold_awaited()
    assert whole.count() == 0, "it needs no worker thread"
    packages[0]["key"] = "b"
    assert whole.hold() and whole.hold_live(), "the other checks do not ask it"
    assert not await whole.hold_awaited()
    packages[0]["key"] = "a"
    assert not await part.hold_awaited(), "the part was found changed"


@pytest.mark.asyncio
async def test_a_reading_that_fails_is_a_change():
    def stalled():
        raise RuntimeError("the resolver stalled")

    async def gone():
        raise RuntimeError("the manager stopped")

    facts = ReadFacts()
    facts.value(stalled, "answered")
    facts.live(stalled, "answered")
    facts.awaited(gone, "answered")
    facts.seal()
    assert not facts.hold()
    assert not facts.hold_live()
    assert not await facts.hold_awaited()


def test_a_part_speaks_for_what_it_read(tmp_path):
    skill = _tree(tmp_path) / "SKILL.md"
    count = [0]
    part = ReadFacts()
    part.stat(str(skill))
    part.live(lambda: count[0], 0)
    whole = ReadFacts()
    whole.include(part)
    whole.seal()
    assert not whole.provable, "the part is not sealed"
    part.seal()
    assert whole.provable
    assert whole.count() == 1
    assert whole.hold() and whole.hold_live()
    count[0] += 1
    assert not whole.hold_live()
    _same_size_edit(skill)
    assert not whole.hold()


def test_a_step_a_part_already_vouches_for_is_not_noted_again(tmp_path):
    """The step was read after the part noted it, so a change since then ends the part."""
    folder = _tree(tmp_path)
    (folder / "sub").mkdir()
    part = ReadFacts()
    _step(part, folder)
    _step(part, folder / "sub")
    part.stat(str(folder / "SKILL.md"))
    _sealed(part)
    whole = ReadFacts()
    whole.include(part)
    for path in (folder, folder / "sub", folder / "SKILL.md"):
        _step(whole, path)
    assert _sealed(whole).count() == part.count()
    (folder / "sub").rmdir()
    assert not whole.hold()


def test_a_step_that_changed_since_the_part_is_a_question_of_its_own(tmp_path):
    folder = _tree(tmp_path)
    part = ReadFacts()
    _step(part, folder / "later")
    whole = ReadFacts()
    whole.include(_sealed(part))
    (folder / "later").mkdir()
    _step(whole, folder / "later")
    assert _sealed(whole).count() == part.count() + 1
    assert not whole.hold(), "the part saw the folder before it was made"


@pytest.fixture
def aging(monkeypatch) -> ManualClock:
    """A system that shows no change time, where facts end with their oldest reading."""
    clock = ManualClock()
    clock.install(monkeypatch, read_facts)
    limit = 60.0
    monkeypatch.setattr(
        read_facts, "UNSEEN_REWRITE_AGE_S", limit
    )  # flake-ok: an age on a ManualClock, nothing waits for it
    return clock


def test_facts_are_as_old_as_the_oldest_reading_they_rest_on(aging):
    """Each level of an answer built from another would otherwise start the count anew."""
    part = _sealed(ReadFacts())
    aging.advance(40)
    whole = ReadFacts()
    whole.include(part)
    top = ReadFacts()
    top.include(_sealed(whole))
    _sealed(top)
    assert [whole.read_at, top.read_at] == [part.read_at] * 2
    young = _sealed(ReadFacts())
    aging.advance(20)
    assert top.hold_live() and top.hold()
    aging.advance(1)
    for check in (ReadFacts.hold_live, ReadFacts.hold):
        assert [check(facts) for facts in (top, whole, part, young)] == [False] * 3 + [True]


def test_facts_take_over_the_age_of_a_value_that_was_kept_elsewhere(aging):
    read_at = aging.monotonic()
    aging.advance(50)
    facts = ReadFacts()
    facts.as_old_as(read_at)
    facts.as_old_as(aging.monotonic())
    facts.seal()
    aging.advance(10)
    assert facts.hold_live() and facts.hold()
    aging.advance(1)
    assert not facts.hold()


def test_facts_never_age_where_a_change_time_can_be_read(monkeypatch):
    clock = ManualClock()
    clock.install(monkeypatch, read_facts)
    monkeypatch.setattr(read_facts, "UNSEEN_REWRITE_AGE_S", None)
    facts = _sealed(ReadFacts())
    clock.advance(1_000_000)
    assert facts.hold_live() and facts.hold()
    assert not read_facts.half_used(facts.read_at)


def test_a_build_takes_over_only_what_has_half_its_time_left(aging):
    """Else every reading would end at a time of its own, and each end is a build."""
    read_at = aging.monotonic()
    aging.advance(30)
    assert not read_facts.half_used(read_at)
    aging.advance(1)
    assert read_facts.half_used(read_at)


@pytest.mark.skipif(os.name == "nt", reason="st_ctime_ns is the creation time")
def test_a_rewrite_that_puts_the_modification_time_back_is_found(tmp_path):
    """The change time is what speaks for the file; nothing sets that one back."""
    skill = _tree(tmp_path) / "SKILL.md"
    facts = ReadFacts()
    before = facts.stat(str(skill))
    assert _sealed(facts).hold()

    def rewritten() -> bool:
        skill.write_text("bbbb", encoding="utf-8")
        os.utime(skill, ns=(OLD_NS, OLD_NS))
        return os.stat(skill).st_ctime_ns != before.st_ctime_ns

    wait_until(rewritten, describe=lambda: "the file system clock did not move")
    after = os.stat(skill)
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert not facts.hold()

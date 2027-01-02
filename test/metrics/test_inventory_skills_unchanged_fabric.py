"""The installed-skills gauge walks the skill folders only after a change, Runtime Fabric on.

It reads every five minutes for as long as the gateway lives. A walk of every folder and a
rewrite of the stored list each time is work nobody asked for while nothing changed, and a
change the person makes by hand, which no counter of Crew's tells of, still has to show as
soon as it does with a walk at every reading: in the reading after the one that meets it.
So does a skill that one walk missed because its folder could not be listed for a moment.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from kiro_crew import security
from kiro_crew import skills as sk
from kiro_crew.atomic_write import rename_with_retry
from kiro_crew.config.loader import config_dir
from kiro_crew.metrics import inventory_gauges as ig
from kiro_crew.metrics import inventory_skills_fabric as fabric
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.platform.defaults import DefaultMcpToolingProvider
from kiro_crew.skill_runtime import shared_walk
from kiro_crew.skill_search_index import SkillSearchIndex
from kiro_crew.testing.wait import default_timeout, wait_until

#: A wall clock long after every file here was written.
_LATER = 4e9

links = pytest.mark.skipif(sys.platform == "win32", reason="making a link needs a privilege")

#: A folder a walk could not list, and what the gauge counts after it: of four skills.
_MISSED = pytest.mark.parametrize("folder, count", [(".", 0), ("delta", 3)])


def _skill(folder: Path, line: str = "description: d") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    text = f"---\nname: {folder.name}\n{line}\n---\n\nbody\n"
    (folder / "SKILL.md").write_text(text, encoding="utf-8")


@pytest.fixture
def root(monkeypatch: pytest.MonkeyPatch, runtime_fabric_on: None) -> Iterator[Path]:
    """The data home's skills folder with three skills and a folder that holds none."""
    folder = config_dir() / "skills"
    for name in ("alpha", "beta", "gamma"):
        _skill(folder / name)
    (folder / "none").mkdir()
    monkeypatch.setattr(sk, "_COLD_CATALOG_WAIT_SECS", default_timeout())
    monkeypatch.setattr(fabric, "wall_clock", lambda: _LATER)
    ig.reset_for_testing()
    yield folder
    loader = ig._skills_loader
    ig.reset_for_testing()
    if loader is not None:
        loader.close()


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``"walk"`` for each walk of the skills folder, ``"store"`` for each write of the list."""
    log: list[str] = []
    folder = config_dir() / "skills"
    walk, store = sk._iter_skill_files, SkillSearchIndex.store_catalog

    def walked(base: Path, **kwargs: object) -> list[tuple[str, Path]]:
        if base == folder:
            log.append("walk")
        return walk(base, **kwargs)  # type: ignore[arg-type]

    def stored(self: SkillSearchIndex, *args: object, **kwargs: object) -> str:
        log.append("store")
        return store(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(sk, "_iter_skill_files", walked)
    monkeypatch.setattr(SkillSearchIndex, "store_catalog", stored)
    return log


def _five_minutes_pass() -> None:
    loader = ig._skills_loader
    if loader is not None:
        with loader._catalog_lock:
            for scope, (_until, rows) in list(loader._iter_cache.items()):
                loader._iter_cache[scope] = (0.0, rows)
    shared_walk._SHARED_WALKS.clear()  # no other loader walked within the last minute
    with ig._lock:
        ig._cache.clear()


def _reading() -> int | None:
    """What the gauge reads five minutes after the last time; a walk it started has ended."""
    _five_minutes_pass()
    count = ig.read_installed_skills()
    wait_until(lambda: not ig._skills_loader._catalog_refreshes)
    return count


def test_folders_that_did_not_change_are_walked_once(root: Path, walks: list[str]) -> None:
    assert [_reading() for _ in range(5)] == [3] * 5
    assert walks == ["walk", "store"]


@pytest.mark.parametrize(
    "change, count",
    [
        pytest.param(lambda root: _skill(root / "delta"), 4, id="a skill copied in"),
        pytest.param(lambda root: shutil.rmtree(root / "alpha"), 2, id="a skill removed"),
        pytest.param(lambda root: _skill(root / "none"), 4, id="a skill in a folder that had none"),
        pytest.param(lambda root: _skill(root / "alpha" / "in"), 4, id="a skill inside another"),
        pytest.param(lambda root: (root / "beta" / "SKILL.md").unlink(), 2, id="a file removed"),
        pytest.param(lambda root: _skill(root / "beta", "app: none"), 3, id="a file edited"),
    ],
)
def test_a_change_by_hand_is_walked_once_and_then_told(
    root: Path, walks: list[str], change: Callable[[Path], None], count: int
) -> None:
    assert _reading() == 3
    walks.clear()
    change(root)
    assert _reading() == 3  # this reading starts the walk, as one without a change does in main
    assert [_reading(), _reading()] == [count] * 2
    assert walks == ["walk", "store"]


@links
def test_a_link_whose_target_appears_is_followed(root: Path) -> None:
    target = config_dir() / "apps" / "maker" / "skills" / "delta"
    (root / "linked").symlink_to(target, target_is_directory=True)
    assert [_reading(), _reading()] == [3, 3]
    _skill(target)
    _reading()
    assert _reading() == 4


def test_a_skill_copied_in_while_the_walk_runs_is_found(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    walk = sk._iter_skill_files
    late = [root / "delta"]

    def walked(base: Path, **kwargs: object) -> list[tuple[str, Path]]:
        rows = walk(base, **kwargs)  # type: ignore[arg-type]
        if base == root and late:
            _skill(late.pop())
        return rows

    monkeypatch.setattr(sk, "_iter_skill_files", walked)
    assert [_reading(), _reading()] == [3, 3]
    assert _reading() == 4


@pytest.mark.skipif(sys.platform == "win32", reason="no time there tells of such a copy")
def test_a_copy_that_puts_the_folders_old_time_back_is_found(root: Path) -> None:
    assert _reading() == 3
    before = root.stat()
    _skill(root / "delta")
    os.utime(root, ns=(before.st_atime_ns, before.st_mtime_ns))
    _reading()
    assert _reading() == 4


def test_only_what_a_walk_enters_is_listed(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _skill(root / "alpha" / "node_modules" / "vendored")
    monkeypatch.setattr(fabric, "is_sensitive_resolved_path", lambda real: real.endswith("beta"))
    marked = {Path(path).relative_to(root).as_posix() for path in fabric._marks([root])[0]}
    assert marked == {".", "alpha", "alpha/SKILL.md", "beta", "gamma", "gamma/SKILL.md", "none"}


@links
def test_a_link_out_of_the_allowed_folders_is_not_listed(root: Path, tmp_path: Path) -> None:
    _skill(tmp_path / "repository" / "deep" / "one")
    (root / "linked").symlink_to(tmp_path / "repository", target_is_directory=True)
    marked, _files = fabric._marks([root])
    assert str(root / "linked") in marked
    assert not [path for path in marked if path.startswith(str(root / "linked") + os.sep)]


@pytest.mark.parametrize(
    "make, count",
    [
        pytest.param(lambda odd, _out: (odd / "SKILL.md").mkdir(), 3, id="a folder"),
        pytest.param(
            lambda odd, out: (odd / "SKILL.md").symlink_to(out), 3, id="a link out", marks=links
        ),
        pytest.param(
            lambda odd, _out: (odd / "SKILL.md").symlink_to("gone"),
            4,
            id="a dead link",
            marks=links,
        ),
        pytest.param(
            lambda odd, _out: (odd / "notes").symlink_to("../notes.md"), 3, id="notes", marks=links
        ),
    ],
)
def test_an_odd_file_is_no_reason_to_walk_again(
    root: Path,
    walks: list[str],
    tmp_path: Path,
    make: Callable[[Path, Path], None],
    count: int,
) -> None:
    """Each walk leaves it out, or lists it though nothing is there: so do the marks."""
    _skill(tmp_path / "repository")
    (root / "notes.md").write_text("no skill\n", encoding="utf-8")
    (root / "odd").mkdir()
    make(root / "odd", tmp_path / "repository" / "SKILL.md")
    assert [_reading() for _ in range(3)] == [count] * 3
    assert walks == ["walk", "store"]


@pytest.fixture
def edition(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[Path]:
    """The skill folders the edition names, at first one that holds one skill."""
    named = [tmp_path / "edition"]
    _skill(named[0] / "delta")
    monkeypatch.setattr(DefaultMcpToolingProvider, "extra_skills", lambda self: list(named))
    return named


def test_an_edition_folder_that_stays_asks_the_path_resolver_nothing(
    root: Path, walks: list[str], edition: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """It stops its children after a minute, so one question at each reading starts them all."""
    asked: list[str] = []
    ask = security.paths._run_resolution_bounded

    def asking(path: str, *args: object, **kwargs: object) -> object:
        asked.append(path)
        return ask(path, *args, **kwargs)

    monkeypatch.setattr(security.paths, "_run_resolution_bounded", asking)
    assert _reading() == 4
    assert asked, "the folder is screened when the loader takes it"
    asked.clear()
    walks.clear()
    assert [_reading(), _reading()] == [4, 4]
    assert (asked, walks) == ([], [])


def _points_elsewhere(named: list[Path]) -> None:
    named[0].unlink()
    named[0].symlink_to(named[0].parent / "next", target_is_directory=True)


@pytest.mark.parametrize(
    "linked, change, count",
    [
        pytest.param(False, lambda named: named.append(named[0].parent / "next"), 5, id="one more"),
        pytest.param(
            False, lambda named: named.insert(0, named.pop().parent / "next"), 5, id="another"
        ),
        pytest.param(False, lambda named: named.clear(), 3, id="none"),
        pytest.param(True, _points_elsewhere, 5, id="a link that leads elsewhere", marks=links),
    ],
)
def test_an_edition_that_names_other_folders_is_walked_once_and_then_told(
    root: Path,
    walks: list[str],
    edition: list[Path],
    linked: bool,
    change: Callable[[list[Path]], None],
    count: int,
) -> None:
    for name in ("delta", "epsilon"):
        _skill(edition[0].parent / "next" / name)
    if linked:
        rename_with_retry(edition[0], edition[0].parent / "first")
        edition[0].symlink_to(edition[0].parent / "first", target_is_directory=True)
    assert _reading() == 4
    walks.clear()
    change(edition)
    _reading()
    assert [_reading(), _reading()] == [count] * 2
    assert walks == ["walk", "store"]


def _configured_too(named: list[Path]) -> None:
    settings = {"skills": {"extra_paths": [str(named[0])]}}
    (config_dir() / "config.json").write_text(json.dumps(settings), encoding="utf-8")


@pytest.mark.parametrize(
    "name",
    [
        pytest.param(lambda named: named.append(named[0]), id="twice"),
        pytest.param(lambda named: named.append(named[0].parent / "gone"), id="one that is gone"),
        pytest.param(lambda named: named.append(Path("~") / named.pop().name), id="from the home"),
        pytest.param(_configured_too, id="in the configuration too"),
    ],
)
def test_the_way_an_edition_names_a_folder_is_no_reason_to_walk_again(
    root: Path,
    walks: list[str],
    edition: list[Path],
    monkeypatch: pytest.MonkeyPatch,
    name: Callable[[list[Path]], None],
) -> None:
    for home in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(home, str(edition[0].parent))
    name(edition)
    assert [_reading() for _ in range(3)] == [4] * 3
    assert walks == ["walk", "store"]


def test_a_folder_the_edition_named_before_it_was_there_is_found(
    root: Path, edition: list[Path]
) -> None:
    late = edition[0].parent / "late"
    edition.append(late)
    assert _reading() == 4
    _skill(late / "epsilon")
    _reading()
    assert _reading() == 5
    _skill(late / "zeta")
    _reading()
    assert _reading() == 6


def test_an_edition_folder_that_one_screening_refused_is_taken_at_the_next_reading(
    root: Path, edition: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path resolver that does not answer in time counts as a refusal."""
    folder, screen = edition.pop(), sk.is_sensitive_path
    assert _reading() == 3
    late = [True]
    monkeypatch.setattr(
        sk,
        "is_sensitive_path",
        lambda path: bool(late) and late.pop() or screen(path),
    )
    edition.append(folder)
    _reading()
    assert late == []
    _reading()
    assert _reading() == 4


@pytest.mark.parametrize(
    "error, built", [(OSError, ["walk", "store"]), (PlatformCompositionError, [])]
)
def test_an_edition_that_cannot_be_asked_is_left_to_mains_build(
    root: Path, walks: list[str], edition: list[Path], error: type[Exception], built: list[str]
) -> None:
    """It keeps the folders it has, tells what is wrong, and the loader keeps its worker."""
    assert _reading() == 4
    worker = ig._skills_loader._catalog_worker

    def fails(self: object) -> list[Path]:
        raise error("no answer")

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(DefaultMcpToolingProvider, "extra_skills", fails)
        walks.clear()
        assert [_reading(), _reading()] == [4, 4]
        assert walks == built * 2
    _skill(edition[0] / "epsilon")
    _reading()
    assert _reading() == 5
    assert ig._skills_loader._catalog_worker is worker and worker.is_alive()


def test_an_app_that_is_switched_off_takes_its_skills_out_without_a_walk(
    root: Path, walks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _skill(root / "owned", "app: maker")
    assert _reading() == 4
    walks.clear()
    monkeypatch.setattr(ig._skills_loader, "_get_disabled_app_names", lambda: frozenset({"maker"}))
    assert _reading() == 3
    assert walks == []


def test_a_stored_list_is_walked_before_it_is_kept(root: Path) -> None:
    """The index's list is another loader's, and a skill copied in since moved nothing in it."""
    other = sk.SkillsLoader(install_builtins=False)
    assert len(other._iter_visible()) == 3
    wait_until(lambda: not other._catalog_refreshes)
    _skill(root / "delta")
    assert _reading() == 3
    _reading()
    assert _reading() == 4


def test_a_walk_that_was_thrown_away_vouches_for_no_older_list(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _reading() == 3
    store = SkillSearchIndex.store_catalog
    answers = ["stale"]  # another process changed the catalog while this walk ran

    def stored(self: SkillSearchIndex, *args: object, **kwargs: object) -> str:
        return answers.pop() if answers else store(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(SkillSearchIndex, "store_catalog", stored)
    _skill(root / "delta")
    assert [_reading(), _reading()] == [3, 3]
    assert _reading() == 4


@pytest.fixture
def closed(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    """Folders that cannot be listed, as all of them while no descriptor is free."""
    paths: set[str] = set()
    scandir = os.scandir

    def listed(path: str = ".") -> object:
        if str(path) in paths:
            raise OSError(errno.EMFILE, "Too many open files", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", listed)
    return paths


@_MISSED
def test_a_folder_that_could_not_be_listed_for_a_moment_is_walked_again(
    root: Path, walks: list[str], closed: set[str], folder: str, count: int
) -> None:
    assert _reading() == 3
    _skill(root / "delta")
    closed.add(str(root / folder))
    assert _reading() == 3
    closed.clear()
    assert [_reading(), _reading()] == [count, 4]
    walks.clear()
    assert _reading() == 4
    assert walks == []


@_MISSED
def test_a_folder_that_only_the_walk_could_not_list_is_walked_again(
    root: Path, closed: set[str], monkeypatch: pytest.MonkeyPatch, folder: str, count: int
) -> None:
    """Every mark was taken, and by the marks alone that walk's list would be kept."""
    walk, once = sk._iter_skill_files, [str(root / folder)]

    def walked(base: Path, **kwargs: object) -> list[tuple[str, Path]]:
        closed.update(once)
        once.clear()
        rows = walk(base, **kwargs)  # type: ignore[arg-type]
        closed.clear()
        return rows

    assert _reading() == 3
    _skill(root / "delta")
    monkeypatch.setattr(sk, "_iter_skill_files", walked)
    assert [_reading(), _reading(), _reading()] == [3, count, 4]


@links
def test_a_link_that_could_not_be_looked_at_for_a_moment_is_looked_at_again(
    root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both looks take it for a folder of its own, so the walk lists what lies outside."""
    _skill(tmp_path / "outside" / "hidden")
    (root / "out").symlink_to(tmp_path / "outside", target_is_directory=True)
    lstat, unseen = os.lstat, [True]

    def looked_at(path: str, **kwargs: object) -> os.stat_result:
        if unseen and os.fspath(path) == str(root / "out"):
            raise OSError(errno.EIO, "Input/output error", str(path))
        return lstat(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "lstat", looked_at)
    assert _reading() == 4
    unseen.clear()
    _reading()
    assert _reading() == 3


@links
def test_a_link_to_a_file_that_cannot_be_read_hides_no_skill(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The walk never asks where a link to a file leads."""
    (root / "notes").symlink_to(root / "alpha" / "SKILL.md")
    readlink = os.readlink

    def read(path: str, **kwargs: object) -> str:
        if os.fspath(path) == str(root / "notes"):
            raise OSError(errno.EIO, "Input/output error", str(path))
        return readlink(path, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "readlink", read)
    assert _reading() == 3
    _skill(root / "delta")
    _reading()
    assert _reading() == 4


@pytest.mark.skipif(
    sys.platform == "win32" or not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="a mode keeps nobody out here",
)
def test_a_folder_that_can_be_listed_but_not_entered_is_told_as_a_walk_tells_it(
    root: Path, closed: set[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A walk that missed it for a moment is not kept, though every other skill was found."""
    walk, once = sk._iter_skill_files, [str(root / "alpha")]

    def walked(base: Path, **kwargs: object) -> list[tuple[str, Path]]:
        closed.update(once)
        once.clear()
        rows = walk(base, **kwargs)  # type: ignore[arg-type]
        closed.clear()
        return rows

    (root / "alpha").chmod(0o400)
    try:
        monkeypatch.setattr(sk, "_iter_skill_files", walked)
        assert _reading() == 2
        _reading()
        assert _reading() == len(walk(root)) == 3
    finally:
        (root / "alpha").chmod(0o700)


def test_an_app_line_that_could_not_be_read_for_a_moment_is_read_again(
    root: Path, walks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _skill(root / "owned", "app: maker")
    assert _reading() == 4
    walks.clear()
    loader = ig._skills_loader
    read, failing = loader._cached_frontmatter, [root / "owned" / "SKILL.md"]

    def cached(path: Path, **kwargs: object) -> dict[str, str]:
        if path in failing:
            failing.clear()
            raise OSError(errno.EMFILE, "Too many open files", str(path))
        return read(path, **kwargs)

    monkeypatch.setattr(loader, "_cached_frontmatter", cached)
    monkeypatch.setattr(loader, "_get_disabled_app_names", lambda: frozenset({"maker"}))
    assert [_reading(), _reading()] == [4, 3]
    assert walks == []


def test_a_folder_that_hangs_holds_up_no_reading(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A network mount can hang. The look waits for it where main's walk does."""
    assert _reading() == 3
    mark, answers = fabric._mark, threading.Event()

    def hangs(path: str) -> tuple[int, ...] | None:
        assert answers.wait(default_timeout())
        return mark(path)

    monkeypatch.setattr(fabric, "_mark", hangs)
    _five_minutes_pass()
    assert ig.read_installed_skills() == 3
    ((ended, _generation),) = ig._skills_loader._catalog_refreshes.values()
    answers.set()
    assert ended.wait(default_timeout())
    assert not ig._skills_loader._catalog_refreshes


def test_a_folder_changed_a_moment_before_the_walk_is_walked_once_more(
    root: Path, walks: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """One step of a file system's clock can hold that change and one just after the walk."""
    newest = max(path.stat().st_mtime for path in root.rglob("*"))
    monkeypatch.setattr(fabric, "wall_clock", lambda: newest + 1.0)
    _reading()
    monkeypatch.setattr(fabric, "wall_clock", lambda: _LATER)
    _reading()
    assert walks == ["walk", "store"] * 2
    _reading()
    assert walks == ["walk", "store"] * 2


@pytest.mark.usefixtures("runtime_fabric_off")
def test_the_switch_off_walks_with_mains_own_loader(root: Path, walks: list[str]) -> None:
    assert [_reading(), _reading()] == [3, 3]
    assert type(ig._skills_loader) is sk.SkillsLoader
    assert walks == ["walk", "store"] * 2

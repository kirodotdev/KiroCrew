"""A warm skill listing reads its rows on the calling thread, not on a fresh pool.

``list_skills()`` runs at every session start, spawn and Skills-page poll. From
``_CATALOG_READ_BATCH`` entries it read every row through a thread pool opened
and joined on each call, even when the walk's fingerprints and the stored
metadata already answered every unconfined row without a syscall. The pool is
kept for the case it exists for: that many rows that really touch the disk.
The ``owned`` flag of each row comes from one memo of directory answers per
call, which must equal ``Path.is_relative_to`` for every path.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from kiro_crew import skills as sk
from kiro_crew.skill_runtime import listing
from kiro_crew.skills import SkillsLoader

_BATCH = 4
_SKILLS = 6

_STAMP_NS = 1_700_000_000_000_000_000

_SKILL_TEXT = "---\nname: {name}\ndescription: {name} description\n{extra}---\n# {name}\n\nbody\n"


@pytest.fixture(autouse=True)
def _close_skills_loaders(close_skills_loaders):
    """Release every loader this module builds, with its index and its worker."""


class _PoolRecorder:
    """Counts the thread pools the listing opens and passes every use through."""

    def __init__(self) -> None:
        self.opened = 0
        self._real = listing.ThreadPoolExecutor

    def __call__(self, *args: object, **kwargs: object):
        self.opened += 1
        return self._real(*args, **kwargs)


@pytest.fixture
def pool_recorder(monkeypatch: pytest.MonkeyPatch) -> _PoolRecorder:
    recorder = _PoolRecorder()
    monkeypatch.setattr(listing, "ThreadPoolExecutor", recorder)
    monkeypatch.setattr(sk, "_CATALOG_READ_BATCH", _BATCH)
    return recorder


def _write(path: Path, text: str, offset: int) -> None:
    """Write *text* with a fixed mtime, so two trees of the same content fingerprint alike."""
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(_STAMP_NS + offset, _STAMP_NS + offset))


def _seed(root: Path, names: list[str]) -> None:
    for position, name in enumerate(names):
        extra = "always: true\n" if position % 2 == 0 else ""
        skill_dir = root / name
        skill_dir.mkdir(parents=True)
        _write(skill_dir / "SKILL.md", _SKILL_TEXT.format(name=name, extra=extra), position)


def _names() -> list[str]:
    return [f"skill-{i}" for i in range(_SKILLS)]


def _loader(root: Path) -> SkillsLoader:
    return SkillsLoader(skills_path=root, install_builtins=False)


def _comparable(rows: list[dict]) -> list[dict]:
    """Rows with the stat identity left out: a second tree has its own inodes."""
    return [{**row, "fingerprint": row["fingerprint"].split(":")[3:]} for row in rows]


class TestWarmListingOpensNoPool:
    def test_the_first_listing_reads_through_the_pool_and_a_warm_one_does_not(
        self, tmp_path: Path, pool_recorder: _PoolRecorder
    ) -> None:
        root = tmp_path / "skills"
        _seed(root, _names())
        loader = _loader(root)

        cold = loader.list_skills()
        assert pool_recorder.opened == 1, "precondition: a cold read of many rows uses the pool"
        assert loader._catalog_fingerprint_hint(None), "precondition: the walk fingerprinted rows"

        warm = loader.list_skills()
        warm_again = loader.list_skills()

        assert pool_recorder.opened == 1
        assert warm == cold
        assert warm_again == cold

    def test_the_scoped_listing_a_session_start_takes_opens_no_pool_when_warm(
        self, tmp_path: Path, pool_recorder: _PoolRecorder
    ) -> None:
        root = tmp_path / "skills"
        _seed(root, _names())
        loader = _loader(root)
        loader.scoped_skills(project_dir=None, only=None)
        opened_cold = pool_recorder.opened

        rows = loader.scoped_skills(project_dir=None, only=None)

        assert pool_recorder.opened == opened_cold
        assert sorted(row["key"] for row in rows) == sorted(_names())


class TestPoolStaysForRowsThatTouchTheDisk:
    def _without_hints(self, loader: SkillsLoader, root: Path, count: int) -> None:
        """Drop the walk's fingerprint for the first *count* skills, as a restart would."""
        real = dict(loader._catalog_fingerprint_hint(None))
        dropped = {str(root / name / "SKILL.md") for name in _names()[:count]}
        kept = {path: value for path, value in real.items() if path not in dropped}
        loader._catalog_fingerprint_hint = lambda project_dir: kept  # type: ignore[method-assign]

    def test_fewer_unhinted_rows_than_the_batch_read_on_the_calling_thread(
        self, tmp_path: Path, pool_recorder: _PoolRecorder
    ) -> None:
        root = tmp_path / "skills"
        _seed(root, _names())
        loader = _loader(root)
        loader.list_skills()
        self._without_hints(loader, root, _BATCH - 1)
        opened = pool_recorder.opened

        rows = loader.list_skills()

        assert pool_recorder.opened == opened
        assert sorted(row["key"] for row in rows) == sorted(_names())

    def test_a_batch_of_unhinted_rows_is_read_through_the_pool(
        self, tmp_path: Path, pool_recorder: _PoolRecorder
    ) -> None:
        root = tmp_path / "skills"
        _seed(root, _names())
        loader = _loader(root)
        loader.list_skills()
        self._without_hints(loader, root, _BATCH)
        opened = pool_recorder.opened

        rows = loader.list_skills()

        assert pool_recorder.opened == opened + 1
        assert sorted(row["key"] for row in rows) == sorted(_names())


class TestRowsEqualWhicheverBranchReadsThem:
    def test_cold_warm_and_edited_listings_equal_an_always_inline_read(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        names = _names()
        pooled_root = tmp_path / "pooled" / "skills"
        inline_root = tmp_path / "inline" / "skills"
        for root in (pooled_root, inline_root):
            _seed(root, names)
            (root / "binary").mkdir()
            (root / "binary" / "SKILL.md").write_bytes(b"\xff\xfe" + b"x\x00" * 8)
            (root / "page").mkdir()
            _write(root / "page" / "SKILL.md", "---\nname: page\n---\n<!DOCTYPE html><html>", 50)

        def listings(root: Path, batch: int) -> list[list[dict]]:
            monkeypatch.setattr(sk, "_CATALOG_READ_BATCH", batch)
            loader = _loader(root)
            seen = [loader.list_skills(), loader.list_skills()]
            target = root / names[1] / "SKILL.md"
            edited = _SKILL_TEXT.format(name=names[1], extra="always: true\n") + "more\n"
            _write(target, edited, 100)
            loader._invalidate_iter_cache()
            seen.append(loader.list_skills())
            return [_comparable(rows) for rows in seen]

        def normalised(sets: list[list[dict]], root: Path) -> str:
            # repr() doubles Windows backslashes, so match the root as repr spells it.
            return repr(sets).replace(repr(str(root))[1:-1], "<root>")

        pooled = listings(pooled_root, _BATCH)
        inline = listings(inline_root, 10**6)

        assert normalised(pooled, pooled_root) == normalised(inline, inline_root)
        assert [row["key"] for row in pooled[0]] == [row["key"] for row in inline[0]]
        assert "binary" not in {row["key"] for row in pooled[0]}
        assert "page" not in {row["key"] for row in pooled[0]}


class TestOwnedCheckerEqualsPathlib:
    @pytest.mark.parametrize(
        ("flavour", "root", "paths"),
        [
            (
                PurePosixPath,
                "/srv/app/crew/skills",
                [
                    "/srv/app/crew/skills",
                    "/srv/app/crew/skills/a/SKILL.md",
                    "/srv/app/crew/skills/pkg/deep/x/SKILL.md",
                    "/srv/app/crew/skills-extra/a/SKILL.md",
                    "/srv/app/crew/Skills/a/SKILL.md",
                    "/srv/app/crew",
                    "/srv",
                    "/",
                    "/elsewhere/a/SKILL.md",
                    "relative/a/SKILL.md",
                    ".",
                ],
            ),
            (
                PureWindowsPath,
                "C:/Users/U/.kiro/crew/skills",
                [
                    "C:/Users/U/.kiro/crew/skills",
                    "c:/users/u/.kiro/crew/SKILLS/a/SKILL.md",
                    "C:\\Users\\U\\.kiro\\crew\\skills\\pkg\\x\\SKILL.md",
                    "C:/Users/U/.kiro/crew/skills-extra/a/SKILL.md",
                    "D:/Users/U/.kiro/crew/skills/a/SKILL.md",
                    "C:/Users/U",
                    "C:/",
                    "//server/share/skills/a/SKILL.md",
                    "relative/a/SKILL.md",
                ],
            ),
            (PurePosixPath, ".", ["a/SKILL.md", "/a/SKILL.md", ".", "a"]),
        ],
    )
    def test_every_path_gets_the_answer_is_relative_to_gives(
        self, flavour: type, root: str, paths: list[str]
    ) -> None:
        from kiro_crew.skill_runtime.listing import _owned_checker

        base = flavour(root)
        owned = _owned_checker(base)
        candidates = [flavour(path) for path in paths]

        # Asked twice, and in reverse, so memoised answers are read as well as made.
        for candidate in [*candidates, *reversed(candidates)]:
            assert owned(candidate) is candidate.is_relative_to(base), candidate

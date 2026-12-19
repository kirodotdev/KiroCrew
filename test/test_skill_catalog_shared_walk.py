"""Loaders of one root set in a process share one revalidation walk.

Each test counts the walks every loader's real enumeration runs, under a
:class:`ManualClock` the catalog reads, so "the TTL ran out" is a clock step
rather than a sleep.
"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from kiro_crew import skills as skills_module
from kiro_crew.skill_runtime import catalog as catalog_module
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import default_timeout, wait_until

_WAIT = 30.0


def _skill(root: Path, key: str) -> None:
    path = root / key / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nname: {key}\ndescription: d\n---\n# H\nbody\n", encoding="utf-8")


def _keys(loader: SkillsLoader) -> list[str]:
    return sorted(name for name, _path, _within in loader._iter())


def _settled(*loaders: SkillsLoader) -> None:
    # A build pops its refresh entry just before it marks its walk done, so the
    # walks are waited for too, or a later claim could join one that is finishing.
    # ``getattr``: prove.py also runs this file against a base with no shared walks.
    shared = getattr(catalog_module, "shared_walk", None)
    wait_until(
        lambda: all(not loader._catalog_refreshes for loader in loaders)
        and (shared is None or all(w.done.is_set() for w in list(shared._SHARED_WALKS.values()))),
        describe=lambda: "timed out waiting for the catalog builds",
    )


class _Tree:
    """Loaders over one skills root whose real walks are counted (and can be held)."""

    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = home / "skills"
        self.root.mkdir(parents=True)
        self.clock = ManualClock()
        self.clock.install(monkeypatch, catalog_module)
        monkeypatch.setattr(skills_module, "_COLD_CATALOG_WAIT_SECS", default_timeout())
        self._monkeypatch = monkeypatch
        self.walks: list[str] = []
        self.loaders: list[SkillsLoader] = []
        self.held = threading.Event()
        self.held.set()
        self.walking = threading.Event()

    def loader(self, name: str) -> SkillsLoader:
        loader = SkillsLoader(skills_path=self.root, install_builtins=False)
        real = loader._iter_uncached

        def counted(project_key=None):
            self.walks.append(name)
            rows = real(project_key)
            self.walking.set()
            assert self.held.wait(timeout=_WAIT), "the held walk was never released"
            return rows

        self._monkeypatch.setattr(loader, "_iter_uncached", counted)
        self.loaders.append(loader)
        return loader

    def listed(self, *names: str) -> list[SkillsLoader]:
        """The first loader walks cold, the rest serve its stored snapshot, then the TTL ends."""
        _skill(self.root, "alpha")
        _skill(self.root, "beta")
        first = self.loader(names[0])
        assert _keys(first) == ["alpha", "beta"]
        _settled(first)
        rest = [self.loader(name) for name in names[1:]]
        for loader in rest:
            assert _keys(loader) == ["alpha", "beta"]
        assert self.walks == [names[0]], "a cold loader walked over a stored snapshot"
        self.clock.advance(skills_module._ITER_CACHE_TTL_SECS + 1)
        return [first, *rest]

    def close(self) -> None:
        self.held.set()
        for loader in self.loaders:
            loader.close()
            worker = loader._catalog_worker
            if worker is not None:
                worker.join(timeout=_WAIT)
                assert not worker.is_alive(), "a refresh worker outlived its loader"


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    built = _Tree(tmp_path, monkeypatch)
    try:
        yield built
    finally:
        built.close()


def test_two_loaders_revalidate_with_one_walk(tree):
    a, b = tree.listed("a", "b")
    _skill(tree.root, "gamma")

    # Both are served their stale lists at once; their re-walks run behind.
    assert _keys(a) == ["alpha", "beta"]
    assert _keys(b) == ["alpha", "beta"]
    _settled(a, b)

    assert len(tree.walks) == 2, f"revalidation walks: {tree.walks[1:]}"
    assert _keys(a) == _keys(b) == ["alpha", "beta", "gamma"]


def test_a_skill_created_through_one_loader_reaches_the_other_at_its_revalidation(tree):
    a, b = tree.listed("a", "b")
    assert _keys(a) == ["alpha", "beta"]
    _settled(a)

    # As `create_skill` does: write, then invalidate the writing loader.
    _skill(tree.root, "gamma")
    a._invalidate_iter_cache()
    assert _keys(a) == ["alpha", "beta", "gamma"]

    assert _keys(b) == ["alpha", "beta"]
    _settled(a, b)
    assert _keys(b) == ["alpha", "beta", "gamma"]


def test_a_walk_an_invalidation_overtakes_is_not_reused(tree, monkeypatch):
    """A walk an invalidation overtakes while it runs is not handed to a loader waiting on it."""
    from kiro_crew.skill_runtime import shared_walk

    a, b, c = tree.listed("a", "b", "c")
    # c's drop fails, as with a neighbour holding the write lock, so the epoch
    # stays and only the in-process generation records c's invalidation.
    assert c._search_index is not None
    monkeypatch.setattr(c._search_index, "drop_catalog", lambda: False)

    tree.held.clear()
    tree.walking.clear()
    assert _keys(a) == ["alpha", "beta"]
    assert tree.walking.wait(timeout=_WAIT), "a's revalidation walk never ran"
    walk = shared_walk._SHARED_WALKS[a._catalog_scope_id("")]
    joined = threading.Event()

    class _Done(threading.Event):
        def wait(self, timeout=None):
            joined.set()
            return super().wait(timeout)

    walk.done = _Done()
    assert _keys(b) == ["alpha", "beta"]
    assert joined.wait(timeout=_WAIT), "b's revalidation did not wait on a's walk"

    _skill(tree.root, "gamma")
    c._invalidate_iter_cache()
    # c's rebuild registers its walk before any walk is released, so b's retry
    # joins it rather than walking under the epoch c's store is about to move.
    wait_until(lambda: "c" in tree.walks, describe=lambda: "c's rebuild never walked")
    tree.held.set()
    _settled(a, b, c)

    assert _keys(b) == ["alpha", "beta", "gamma"], "b served a walk the invalidation overtook"


def test_an_invalidation_after_a_reuser_took_the_rows_stops_their_publish(tree, monkeypatch):
    """The generation is compared again when the reuser publishes, not only when it joins."""
    from kiro_crew.skill_runtime import shared_walk

    a, b = tree.listed("a", "b")
    assert _keys(a) == ["alpha", "beta"]
    _settled(a)
    assert tree.walks == ["a", "a"]

    real_claim = shared_walk.claim
    landed = threading.Event()

    def claim_then_invalidate(*args, **kwargs):
        walk, rows = real_claim(*args, **kwargs)
        if rows is not None and not landed.is_set():
            # A skill lands and another loader's invalidation moves the process
            # generation (as every `_invalidate_iter_cache` does) after b took a's
            # rows and before b publishes them.
            _skill(tree.root, "gamma")
            shared_walk.move_generation()
            landed.set()
        return walk, rows

    monkeypatch.setattr(shared_walk, "claim", claim_then_invalidate)
    assert _keys(b) == ["alpha", "beta"]
    _settled(b)
    assert landed.is_set(), "b's revalidation did not reuse a's walk"
    assert tree.walks == ["a", "a"]

    # b published nothing, so its list is still due and its next read walks again.
    assert _keys(b) == ["alpha", "beta"]
    _settled(b)
    assert tree.walks == ["a", "a", "b"], "b kept the rows the invalidation overtook"
    assert _keys(b) == ["alpha", "beta", "gamma"]

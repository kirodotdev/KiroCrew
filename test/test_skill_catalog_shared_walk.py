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
    # c's rebuild is also held after its walk, on its own event, so a's ends first.
    c_released = threading.Event()
    c_walk = c._iter_uncached

    def c_held(project_key=None):
        rows = c_walk(project_key)
        assert c_released.wait(timeout=_WAIT), "c's held rebuild was never released"
        return rows

    monkeypatch.setattr(c, "_iter_uncached", c_held)

    class _Done(threading.Event):
        def __init__(self, waited: threading.Event) -> None:
            super().__init__()
            self.waited = waited

        def wait(self, timeout=None):
            self.waited.set()
            return super().wait(timeout)

    tree.held.clear()
    tree.walking.clear()
    assert _keys(a) == ["alpha", "beta"]
    assert tree.walking.wait(timeout=_WAIT), "a's revalidation walk never ran"
    walk = shared_walk._SHARED_WALKS[a._catalog_scope_id("")]
    joined = threading.Event()
    walk.done = _Done(joined)
    assert _keys(b) == ["alpha", "beta"]
    assert joined.wait(timeout=_WAIT), "b's revalidation did not wait on a's walk"

    _skill(tree.root, "gamma")
    try:
        c._invalidate_iter_cache()
        # c's rebuild registers its walk, in a's place, before it walks.
        wait_until(lambda: "c" in tree.walks, describe=lambda: "c's rebuild never walked")
        rebuild = shared_walk._SHARED_WALKS[a._catalog_scope_id("")]
        assert rebuild is not walk, "c's rebuild did not register a walk of its own"
        rejoined = threading.Event()
        rebuild.done = _Done(rejoined)
        # a's walk ends unshared, as the invalidation overtook it, so b's retry
        # joins c's rebuild, still held before its store.
        tree.held.set()
        assert rejoined.wait(timeout=_WAIT), "b's retry did not wait on c's rebuild"
    finally:
        c_released.set()
    # c's store lands its owed drop, so c shares nothing either: b claims again
    # under the epoch that drop moved to, and walks itself.
    _settled(a, b, c)

    assert _keys(b) == ["alpha", "beta", "gamma"], "b served a walk the invalidation overtook"


def test_another_process_s_drop_after_a_reuser_took_the_rows_leaves_its_list_due(tree, monkeypatch):
    """The reuser re-reads the index epoch, which this process's generation does not track."""
    from kiro_crew.skill_runtime import shared_walk

    a, b = tree.listed("a", "b")
    assert _keys(a) == ["alpha", "beta"]
    _settled(a)
    assert tree.walks == ["a", "a"]

    other = a._search_index
    assert other is not None
    real_claim = shared_walk.claim
    scope_id = b._catalog_scope_id("")
    dropped: list[bool] = []

    def claim_then_drop(*args, **kwargs):
        walk, rows = real_claim(*args, **kwargs)
        if rows is not None and not dropped and args[0] == scope_id:
            # Another process creates a skill and commits its drop after b took
            # a's rows: the index epoch moves, this process's generation does not.
            _skill(tree.root, "gamma")
            dropped.append(other.drop_catalog())
        return walk, rows

    monkeypatch.setattr(shared_walk, "claim", claim_then_drop)
    assert _keys(b) == ["alpha", "beta"]
    _settled(b)
    assert dropped == [True], "b's revalidation did not reuse a's walk"
    assert tree.walks == ["a", "a"]

    # b's list is due, so its next read walks again.
    assert _keys(b) == ["alpha", "beta"]
    _settled(b)
    assert tree.walks == ["a", "a", "b"], "b renewed rows another process's drop overtook"
    assert _keys(b) == ["alpha", "beta", "gamma"]


def test_another_process_s_drop_as_a_reuser_publishes_leaves_its_list_due(tree, monkeypatch):
    """The epoch is re-read AFTER the reuser publishes, leaving a drop no gap between the two.

    Re-read first, a drop committing between the re-read and the publish would
    leave the rows it overtook served for a whole TTL.
    """
    a, b = tree.listed("a", "b")
    assert _keys(a) == ["alpha", "beta"]
    _settled(a)
    assert tree.walks == ["a", "a"]

    other = a._search_index
    assert other is not None
    real_publish = catalog_module._publish_locked
    dropped: list[bool] = []

    def publish_then_drop(loader, project_key, rows, *, since=None):
        real_publish(loader, project_key, rows, since=since)
        if loader is b and since is not None and not dropped:
            # Only a reused walk is published with ``since``. Another process
            # creates a skill and commits its drop just after b published a's rows.
            _skill(tree.root, "gamma")
            dropped.append(other.drop_catalog())

    monkeypatch.setattr(catalog_module, "_publish_locked", publish_then_drop)
    assert _keys(b) == ["alpha", "beta"]
    _settled(b)
    assert dropped == [True], "b's revalidation did not reuse a's walk"
    assert tree.walks == ["a", "a"]

    # b's list is due, so its next read walks again.
    assert _keys(b) == ["alpha", "beta"]
    _settled(b)
    assert tree.walks == ["a", "a", "b"], "b kept rows a drop at its publish overtook"
    assert _keys(b) == ["alpha", "beta", "gamma"]


def test_an_invalidation_during_a_reuser_s_expiry_still_retracts_its_list(tree, monkeypatch):
    """An invalidation that saw the reused list before the reuser expired it still deletes it.

    It retracts the lists it saw by identity, so a due copy swapped in for one of
    them would stay served after the mutation returned.
    """
    a, b = tree.listed("a", "b")
    assert _keys(a) == ["alpha", "beta"]
    _settled(a)
    assert tree.walks == ["a", "a"]

    index = b._search_index
    assert index is not None
    real_publish = catalog_module._publish_locked
    real_epoch = index.catalog_epoch
    real_land = catalog_module._land_invalidation_drop
    build_ended: list[threading.Event] = []
    rereading = threading.Event()
    landed = threading.Event()
    waits: list[bool] = []

    def publish(loader, project_key, rows, *, since=None):
        real_publish(loader, project_key, rows, since=since)
        if loader is b and since is not None and not build_ended:
            # Only a reused walk is published with ``since``; b's build sets this
            # event in its ``finally``, after its expiry step.
            build_ended.append(loader._catalog_refreshes[project_key][0])

    def epoch():
        if build_ended and not rereading.is_set():
            # b's re-read after its publish waits for the invalidation's drop.
            rereading.set()
            waits.append(landed.wait(timeout=default_timeout()))
        return real_epoch()

    def land(loader, generation):
        real_land(loader, generation)
        if loader is not b:
            return
        landed.set()
        # The invalidation is held before its ``finally`` until b's build ended.
        waits.append(build_ended[0].wait(timeout=default_timeout()))

    monkeypatch.setattr(catalog_module, "_publish_locked", publish)
    monkeypatch.setattr(index, "catalog_epoch", epoch)
    monkeypatch.setattr(catalog_module, "_land_invalidation_drop", land)
    assert _keys(b) == ["alpha", "beta"]
    assert rereading.wait(timeout=default_timeout()), "b's revalidation did not reuse a's walk"

    # As `create_skill` does: write, then invalidate the writing loader.
    _skill(tree.root, "gamma")
    invalidation = threading.Thread(target=b._invalidate_iter_cache, daemon=True)
    invalidation.start()
    try:
        assert landed.wait(timeout=default_timeout()), "the invalidation's drop never landed"
    finally:
        invalidation.join(timeout=default_timeout())
    assert not invalidation.is_alive(), "the invalidation of b never returned"
    assert waits == [True, True], "b's expiry did not run between the drop and the clear"

    # The mutation is visible as soon as it returns.
    assert _keys(b) == ["alpha", "beta", "gamma"], "b served the list the invalidation retracted"
    _settled(b)
    assert tree.walks == ["a", "a", "b"]

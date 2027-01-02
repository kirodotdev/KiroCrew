from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew.dashboard.handlers import _shared as skill_catalog
from kiro_crew.dashboard.handlers import agent_capabilities as handler
from kiro_crew.testing.wait import wait_until


class _Snapshot:
    def __init__(self, key: str, changed: list[bool] | None = None, complete: bool = True):
        self.entries = {key: Path(f"/{key}/SKILL.md")}
        self._changed = changed or [False]
        self.complete = complete
        self.dir_mtimes: dict[Path, int | None] = {}

    def changed(self) -> bool:
        return self._changed[0]


@pytest.fixture(autouse=True)
def roots(_floor_monkeypatch):
    """The configured skill roots, pinned; a test edits the list to change them."""
    configured = [("kiro-user/", Path("/skills/user"))]
    _floor_monkeypatch.setattr(
        handler, "_skill_key_roots", lambda _view, _session: list(configured)
    )
    return configured


def _patch_render(monkeypatch):
    monkeypatch.setattr(
        handler,
        "skill_uri_for_key",
        lambda key, _view, _catalog: f"skill://{key}",
    )


def _join(worker: threading.Thread) -> None:
    wait_until(
        lambda: not worker.is_alive(),
        describe=lambda: f"thread {worker.name!r} is still alive",
    )
    worker.join()


def test_stable_catalog_reuses_snapshot(monkeypatch):
    _patch_render(monkeypatch)
    walks = 0

    def walk(_view, _session, _roots=None):
        nonlocal walks
        walks += 1
        return _Snapshot("one")

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)

    first = handler._catalog("project")
    first["mutated"] = "by the caller"
    second = handler._catalog("project")

    assert second == {"one": "skill://one"}
    assert walks == 1


def test_a_changed_skill_root_list_rewalks(monkeypatch, roots):
    # ``changed()`` stays False: only the configured roots moved (an
    # ``skills.extra_paths`` edit), which no recorded directory mtime can show.
    _patch_render(monkeypatch)
    snapshots = [_Snapshot("one"), _Snapshot("two"), _Snapshot("one")]
    walks = 0

    def walk(_view, _session, _roots=None):
        nonlocal walks
        snapshot = snapshots[walks]
        walks += 1
        return snapshot

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)

    assert handler._catalog("project") == {"one": "skill://one"}
    roots.append(("", Path("/extra/skills")))
    assert handler._catalog("project") == {"two": "skill://two"}
    assert handler._catalog("project") == {"two": "skill://two"}
    roots.pop()
    assert handler._catalog("project") == {"one": "skill://one"}
    assert walks == 3


def test_an_incomplete_walk_is_not_cached(monkeypatch):
    # A walk that skipped a path it could not verify (a stalled sensitive-path
    # check, a failed listing) may lack skills; the next read must walk again.
    _patch_render(monkeypatch)
    snapshots = [_Snapshot("short", complete=False), _Snapshot("full"), _Snapshot("later")]
    walks = 0

    def walk(_view, _session, _roots=None):
        nonlocal walks
        snapshot = snapshots[walks]
        walks += 1
        return snapshot

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)

    assert handler._catalog("project") == {"short": "skill://short"}
    assert handler._catalog("project") == {"full": "skill://full"}
    assert handler._catalog("project") == {"full": "skill://full"}
    assert walks == 2


def test_the_walk_gets_the_roots_the_cache_keys(monkeypatch, roots):
    _patch_render(monkeypatch)
    walked_roots = []

    def walk(_view, _session, roots_arg=None):
        walked_roots.append(roots_arg)
        return _Snapshot("one")

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)

    handler._catalog("project")
    assert walked_roots == [roots]


def test_the_cache_keeps_the_most_recent_projects(monkeypatch):
    _patch_render(monkeypatch)
    monkeypatch.setattr(handler, "_CATALOG_CACHE_PROJECTS", 2)
    walks: list[str] = []

    def walk(view, _session, _roots=None):
        walks.append(view._slots["member"].project)
        return _Snapshot("one")

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)

    for project in ("a", "b", "a", "c", "a", "b"):
        handler._catalog(project)
    # "a" stays recent, so "b" is the one "c" evicts and "b" walks again.
    assert walks == ["a", "b", "c", "b"]
    assert list(handler._CATALOG_CACHE) == ["a", "b"]


def test_an_oversized_walk_is_answered_but_not_cached(monkeypatch):
    _patch_render(monkeypatch)
    monkeypatch.setattr(handler, "_CATALOG_CACHE_MAX_PATHS", 2)
    walks = 0

    def walk(_view, _session, _roots=None):
        nonlocal walks
        walks += 1
        snapshot = _Snapshot("one")
        snapshot.dir_mtimes = {Path(f"/d{i}"): i for i in range(3)}
        return snapshot

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)

    assert handler._catalog("project") == {"one": "skill://one"}
    assert handler._catalog("project") == {"one": "skill://one"}
    assert walks == 2
    assert handler._CATALOG_CACHE == {}


def _skill_tree(tmp_path: Path) -> Path:
    root = tmp_path / "skills"
    for name in ("alpha", "beta"):
        (root / name).mkdir(parents=True)
        (root / name / "SKILL.md").write_text(f"# {name}\n", encoding="utf-8")
    return root


def _walk(root: Path) -> skill_catalog.SkillCatalogSnapshot:
    entries: dict[str, Path] = {}
    mtimes: dict[Path, int | None] = {}
    skill_catalog._walk_skill_root("kiro-user/", root, entries, mtimes)
    # Stamped past the settle window, so only a recorded path can read as changed.
    walked_at_ns = time.time_ns() + 3 * skill_catalog._CATALOG_SETTLE_NS
    return skill_catalog.SkillCatalogSnapshot(entries, mtimes, walked_at_ns)


def test_a_walk_the_sensitive_path_gate_refused_is_incomplete(tmp_path, monkeypatch):
    root = _skill_tree(tmp_path)
    full = _walk(root)
    assert set(full.entries) == {"kiro-user/alpha", "kiro-user/beta"}
    assert full.complete
    assert not full.changed()

    refused = str(root.resolve() / "beta")
    real = skill_catalog._resolved_path_is_sensitive
    monkeypatch.setattr(
        skill_catalog,
        "_resolved_path_is_sensitive",
        lambda resolved: str(resolved) == refused or real(resolved),
    )
    short = _walk(root)
    assert set(short.entries) == {"kiro-user/alpha"}
    assert not short.complete
    assert short.changed()


def test_a_long_root_list_is_answered_but_not_cached(monkeypatch, roots):
    _patch_render(monkeypatch)
    monkeypatch.setattr(handler, "_CATALOG_CACHE_MAX_PATHS", 2)
    roots.extend([("", Path("/extra/skills"))] * 2)
    walks = 0

    def walk(_view, _session, _roots=None):
        nonlocal walks
        walks += 1
        return _Snapshot("one")

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)

    handler._catalog("project")
    handler._catalog("project")
    assert walks == 2
    assert handler._CATALOG_CACHE == {}


@requires_symlinks
def test_removing_a_linked_skill_target_reads_as_changed(tmp_path):
    root = _skill_tree(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("# linked\n", encoding="utf-8")
    (root / "linked").mkdir()
    (root / "linked" / "SKILL.md").symlink_to(outside / "SKILL.md")
    # Fixed times far apart, so no filesystem clock tick can make them equal.
    os.utime(outside, ns=(1_000_000_000_000, 1_000_000_000_000))
    snapshot = _walk(root)
    assert "kiro-user/linked" in snapshot.entries
    assert not snapshot.changed()

    (outside / "SKILL.md").unlink()
    os.utime(outside, ns=(2_000_000_000_000, 2_000_000_000_000))
    assert snapshot.changed()


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="POSIX non-root")
def test_a_skill_root_that_can_no_longer_be_listed_reads_as_changed(tmp_path):
    root = _skill_tree(tmp_path)
    snapshot = _walk(root)
    assert not snapshot.changed()
    root.chmod(0o311)  # traversable, not listable; the mtime stays as it was
    try:
        assert snapshot.changed()
    finally:
        root.chmod(0o755)


def test_a_later_visit_does_not_clear_a_failed_one(tmp_path, monkeypatch):
    # The same root listed under two prefixes: the first listing fails, the second
    # succeeds. The walk stays incomplete.
    root = _skill_tree(tmp_path)
    real_iterdir = Path.iterdir
    failed: list[Path] = []

    def iterdir(self):
        if self == root and not failed:
            failed.append(self)
            raise PermissionError(self)
        return real_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", iterdir)
    entries: dict[str, Path] = {}
    mtimes: dict[Path, int | None] = {}
    skill_catalog._walk_skill_root("kiro-user/", root, entries, mtimes)
    skill_catalog._walk_skill_root("", root, entries, mtimes)
    snapshot = skill_catalog.SkillCatalogSnapshot(entries, mtimes, 0)
    assert failed == [root]
    assert set(entries) == {"alpha", "beta"}
    assert not snapshot.complete


def test_a_refused_skill_root_is_incomplete(tmp_path, monkeypatch):
    root = _skill_tree(tmp_path)
    monkeypatch.setattr(skill_catalog, "is_sensitive_path", lambda path: path == str(root))
    snapshot = _walk(root)
    assert snapshot.entries == {}
    assert not snapshot.complete
    assert snapshot.changed()


def test_changed_snapshot_invalidates_once(monkeypatch):
    _patch_render(monkeypatch)
    stale = [False]
    snapshots = [_Snapshot("one", stale), _Snapshot("two")]
    walks = 0

    def walk(_view, _session, _roots=None):
        nonlocal walks
        snapshot = snapshots[walks]
        walks += 1
        return snapshot

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)

    assert handler._catalog("project") == {"one": "skill://one"}
    stale[0] = True
    assert handler._catalog("project") == {"two": "skill://two"}
    assert handler._catalog("project") == {"two": "skill://two"}
    assert walks == 2


def test_catalog_lock_is_not_held_during_walk(monkeypatch):
    _patch_render(monkeypatch)
    first_entered = threading.Event()
    second_entered = threading.Event()
    release = threading.Event()
    calls_lock = threading.Lock()
    calls = 0

    def walk(_view, _session, _roots=None):
        nonlocal calls
        with calls_lock:
            calls += 1
            call = calls
        (first_entered if call == 1 else second_entered).set()
        wait_until(release.is_set)
        return _Snapshot(f"skill-{call}")

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)
    results: list[dict[str, str]] = []
    workers = [
        threading.Thread(target=lambda: results.append(handler._catalog("project")))
        for _ in range(2)
    ]
    workers[0].start()
    wait_until(first_entered.is_set)
    workers[1].start()
    wait_until(
        second_entered.is_set,
        describe=lambda: "a filesystem walk held the catalog lock",
    )
    release.set()
    for worker in workers:
        _join(worker)
    assert len(results) == 2


def test_changed_check_after_competing_publish_does_not_hold_catalog_lock(monkeypatch):
    _patch_render(monkeypatch)
    slow_walk_entered = threading.Event()
    release_slow_walk = threading.Event()
    changed_entered = threading.Event()
    release_changed = threading.Event()

    class BlockingSnapshot(_Snapshot):
        def changed(self) -> bool:
            changed_entered.set()
            wait_until(release_changed.is_set)
            return False

    def walk(_view, _session, _roots=None):
        worker = threading.current_thread().name
        if worker == "slow-walker":
            slow_walk_entered.set()
            wait_until(release_slow_walk.is_set)
            return _Snapshot("slow")
        if worker == "publisher":
            return BlockingSnapshot("published")
        return _Snapshot("independent")

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)
    results: dict[str, dict[str, str]] = {}
    slow = threading.Thread(
        name="slow-walker",
        target=lambda: results.setdefault("slow", handler._catalog("project")),
    )
    publisher = threading.Thread(
        name="publisher",
        target=lambda: results.setdefault("publisher", handler._catalog("project")),
    )
    slow.start()
    wait_until(slow_walk_entered.is_set)
    publisher.start()
    _join(publisher)

    release_slow_walk.set()
    wait_until(changed_entered.is_set)
    independent = threading.Thread(
        name="independent",
        target=lambda: results.setdefault("independent", handler._catalog("other-project")),
    )
    independent.start()
    _join(independent)
    assert results["independent"] == {"independent": "skill://independent"}

    release_changed.set()
    _join(slow)
    assert results["publisher"] == results["slow"] == {"published": "skill://published"}

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from kiro_crew.dashboard.handlers import _shared as skill_catalog
from kiro_crew.dashboard.handlers import agent_capabilities as handler
from kiro_crew.testing.wait import wait_until


class _Snapshot:
    def __init__(self, key: str, changed: list[bool] | None = None, complete: bool = True):
        self.entries = {key: Path(f"/{key}/SKILL.md")}
        self._changed = changed or [False]
        self.complete = complete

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

    def walk(_view, _session):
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

    def walk(_view, _session):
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

    def walk(_view, _session):
        nonlocal walks
        snapshot = snapshots[walks]
        walks += 1
        return snapshot

    monkeypatch.setattr(handler, "walk_skill_catalog", walk)

    assert handler._catalog("project") == {"short": "skill://short"}
    assert handler._catalog("project") == {"full": "skill://full"}
    assert handler._catalog("project") == {"full": "skill://full"}
    assert walks == 2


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

    def walk(_view, _session):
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

    def walk(_view, _session):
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

    def walk(_view, _session):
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

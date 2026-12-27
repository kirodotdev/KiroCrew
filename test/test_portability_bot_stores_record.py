"""A carried dashboard record installs unless the package it pins here is another Bot's.

The same real dashboard package and import home as ``test_portability_bot_stores``
(its fixtures and helpers are reused). What keeps a package from being published --
the archive lacks it, the gate refuses it, or the scan of the bound dashboards here
cannot prove no other package is bound to the Bot -- never keeps the record out: the
record installs and the part is ``page_not_rebuilt`` with that reason. Only an
``artifacts/<P>`` here that is not this Bot's own keeps it out.

The record step itself -- the instance lock, the folder, what is set aside and what is
taken back -- is tested here too.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_portability_bot_stores import (  # noqa: F401 - _catalog is an autouse fixture
    _LOCKS,
    BOT,
    HELD,
    NOT_OWNED,
    SLUG,
    UNPINNED_OK,
    _catalog,
    _fail_the_record_publish,
    _Import,
    _names,
    _not_carried,
    _package,
    _page_snapshots,
    _run,
    _save_other_package,
    _Source,
    _tree,
    _unpinned,
)

from conftest import make_dir_link
from kiro_crew import portability_bot_export
from kiro_crew import portability_bot_stores as stores
from kiro_crew.agent_panel import panel_dir
from kiro_crew.artifact_store import dashboard_package as dp
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.dashboard_templates import instance
from kiro_crew.portability_bot_types import BOT_ARTIFACTS_DIR, PartOutcome

OWNED = frozenset({SLUG})


@pytest.fixture
def world(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch) -> tuple[_Source, _Import]:
    return _Source(tmp_path / "src-home", _floor_monkeypatch), _Import(
        tmp_path / "dst-home", _floor_monkeypatch
    )


def _record_installed(mc: Path) -> bool:
    return (mc / "members" / SLUG / "dashboard" / "instance.json").is_file()


def test_a_package_the_archive_lacks_still_installs_the_record(
    world: tuple[_Source, _Import],
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    shutil.rmtree(snap / BOT_ARTIFACTS_DIR / src.package)
    rows = _run(snap, dst.mc)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "page_not_rebuilt", "artifact_missing"
    )
    assert _record_installed(dst.mc)
    assert not os.path.lexists(dst.mc / "artifacts" / src.package)
    assert _page_snapshots() == []


def test_an_unrelated_unreadable_dashboard_blocks_only_the_package(
    world: tuple[_Source, _Import],
) -> None:
    # Another dashboard here that cannot be read leaves the binding unproven: the
    # package is never published next to it, but the record still installs.
    src, dst = world
    snap = dst.snap_from(src)
    broken = _save_other_package(dst.mc, "crewmate:other")
    (dst.mc / "artifacts" / broken / "current.html").write_text("{not json", encoding="utf-8")
    assert not dp.scan_bound_dashboards(ArtifactStore(dst.mc / "artifacts")).complete
    rows = _run(snap, dst.mc)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "page_not_rebuilt", "unreadable_record"
    )
    assert _record_installed(dst.mc)
    assert not os.path.lexists(dst.mc / "artifacts" / src.package)


def test_a_scan_past_its_cap_blocks_only_the_package(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _floor_monkeypatch.setattr(
        dp,
        "scan_bound_dashboards",
        lambda _store=None: dp.BoundScan(bound={}, listed=dp.MAX_BINDING_SCAN + 1, unread=0),
    )
    rows = _run(snap, dst.mc)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "page_not_rebuilt", "unreadable_record"
    )
    assert _record_installed(dst.mc)
    assert not os.path.lexists(dst.mc / "artifacts" / src.package)


def test_an_own_package_here_missing_the_pinned_version_is_artifact_missing(
    world: tuple[_Source, _Import],
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    here = dst.mc / "artifacts" / src.package
    shutil.copytree(snap / BOT_ARTIFACTS_DIR / src.package, here)
    (here / "versions" / f"v{src.version}.html").unlink()
    rows = _run(snap, dst.mc, owned_slugs=OWNED)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "page_not_rebuilt", "artifact_missing"
    )
    assert _record_installed(dst.mc)
    assert _page_snapshots() == []


def test_a_package_here_missing_the_pinned_version_and_bound_elsewhere_is_held(
    world: tuple[_Source, _Import],
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    here = dst.mc / "artifacts" / src.package
    shutil.copytree(snap / BOT_ARTIFACTS_DIR / src.package, here)
    (here / "versions" / f"v{src.version}.html").unlink()
    (here / "current.html").write_text(
        dp.dump_package(_package(bound_to="crewmate:other")), encoding="utf-8"
    )
    rows = _run(snap, dst.mc, owned_slugs=OWNED)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "not_restored", HELD)
    assert not _record_installed(dst.mc)


def test_a_package_here_that_cannot_be_read_keeps_the_record_out(
    world: tuple[_Source, _Import],
) -> None:
    # Whose package it is cannot be told, so no record pinning it is installed.
    src, dst = world
    snap = dst.snap_from(src)
    here = dst.mc / "artifacts" / src.package
    shutil.copytree(snap / BOT_ARTIFACTS_DIR / src.package, here)
    (here / "meta.json").write_text("[1, 2]", encoding="utf-8")
    rows = _run(snap, dst.mc, owned_slugs=OWNED)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "not_restored", "unreadable_record"
    )
    assert not _record_installed(dst.mc)


def test_an_own_package_here_whose_page_fails_the_gate_keeps_the_record(
    world: tuple[_Source, _Import],
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    here = dst.mc / "artifacts" / src.package
    shutil.copytree(snap / BOT_ARTIFACTS_DIR / src.package, here)
    edited = dp.dump_package(_package(html="<p>edited here</p>"))
    for page in (here / "current.html", here / "versions" / f"v{src.version}.html"):
        page.write_text(edited, encoding="utf-8")
    rows = _run(snap, dst.mc, owned_slugs=OWNED)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "page_not_rebuilt", "digest_mismatch"
    )
    assert _record_installed(dst.mc)
    assert _page_snapshots() == []


def test_a_package_publish_that_fails_still_installs_the_record(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _floor_monkeypatch.setattr(stores, "_publish_artifact", lambda *_a: "write_failed")
    rows = _run(snap, dst.mc)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "page_not_rebuilt", "write_failed"
    )
    assert _record_installed(dst.mc)


def test_a_self_merge_whose_kept_record_cannot_rebuild_its_page_is_not_whole(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    # The record and its package are here, only the page snapshot is missing and its
    # rebuild fails: the page could have been brought back and was not, so the part
    # is not whole, with why.
    src, dst = world
    snap = dst.snap_from(src)
    assert _run(snap, dst.mc)["dashboard"] == PartOutcome(BOT.name, "dashboard", "restored")
    for page in _page_snapshots():
        (panel_dir() / page).unlink()
    _floor_monkeypatch.setattr(stores, "_write_page", lambda _slug, _content: "write_failed")
    rows = _run(dst.snap_from(src), dst.mc, owned_slugs=OWNED)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "page_not_rebuilt", "write_failed"
    )
    assert not rows["dashboard"].whole


def _save_lock_on_the_destination() -> None:
    """What a dashboard save leaves before any record: the folder and its lock file."""
    with instance.package_save_lock(SLUG):
        pass


def test_a_save_between_the_publish_and_the_record_step_keeps_its_package(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _on_record_lock(_floor_monkeypatch, _save_lock_on_the_destination)
    _run(snap, dst.mc)
    assert (dst.mc / "artifacts" / src.package / "meta.json").is_file()


def test_a_save_lock_alone_is_no_installed_record(world: tuple[_Source, _Import]) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    rows = _run(snap, dst.mc)
    dash = dst.mc / "members" / SLUG / "dashboard"
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "restored")
    assert (dash / "instance.json").is_file() and (dash / ".package-save.lock").is_file()


def test_a_record_that_does_not_read_back_in_a_folder_that_was_there_is_taken_back_out(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    _floor_monkeypatch.setattr(stores, "_record_state_ok", lambda _slug: False)
    rows = _run(snap, dst.mc)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "not_restored", "unreadable_record"
    )
    assert _names(dst.mc / "members" / SLUG / "dashboard") <= _LOCKS
    assert (dst.mc / "artifacts" / src.package / "meta.json").is_file()


def test_a_record_that_fails_to_publish_leaves_no_versions_behind(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    _fail_the_record_publish(_floor_monkeypatch)
    rows = _run(snap, dst.mc)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "not_restored", "write_failed")
    assert _names(dst.mc / "members" / SLUG / "dashboard") <= _LOCKS


def test_an_apply_during_a_failing_read_back_waits_and_then_stands(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    applier = threading.Thread(target=instance.adopt, args=(SLUG, "fixture-board"))
    asked = threading.Event()
    got: list[bool] = []
    real_try = instance.try_acquire_lock

    def watched(fd: int, **kwargs: Any) -> bool:
        acquired = real_try(fd, **kwargs)
        if threading.current_thread() is applier and not asked.is_set():
            got.append(acquired)
            asked.set()
        return acquired

    def fail_while_an_apply_waits(_slug: str) -> bool:
        applier.start()
        assert asked.wait(timeout=60), "the apply never asked for the lock"
        return False

    _floor_monkeypatch.setattr(instance, "try_acquire_lock", watched)
    _floor_monkeypatch.setattr(stores, "_record_state_ok", fail_while_an_apply_waits)
    rows = _run(snap, dst.mc)
    applier.join(timeout=30)
    assert got == [False]  # the import held the lock, so the apply had to wait
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "not_restored", "unreadable_record"
    )
    assert instance.read(SLUG).template_id == "fixture-board"


def test_versions_that_cannot_move_back_alone_are_not_restored(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    _fail_the_record_publish(_floor_monkeypatch)
    real = stores._move_back

    def versions_stay(mc: Path, parts: Any, stage: Path, name: str) -> bool:
        return parts[-1] != "versions" and real(mc, parts, stage, name)

    _floor_monkeypatch.setattr(stores, "_move_back", versions_stay)
    notes: dict[str, list[str]] = {}
    rows = stores.install_bot_stores(snap, dst.mc, [BOT], allow_unpinned=UNPINNED_OK, notes=notes)
    assert rows[0] == PartOutcome(BOT.name, "dashboard", "not_restored", "write_failed")
    assert f"members/{SLUG}/dashboard/versions" in " ".join(notes[BOT.name])


def test_the_record_step_brings_the_history_too(world: tuple[_Source, _Import]) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    _run(snap, dst.mc)
    assert (dst.mc / "members" / SLUG / "dashboard" / "history.json").is_file()


def test_a_failed_import_leaves_a_folder_no_reader_takes_for_a_dashboard(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    with _floor_monkeypatch.context() as failing:
        failing.setattr(stores, "_record_state_ok", lambda _slug: False)
        _run(snap, dst.mc)
    dash = dst.mc / "members" / SLUG / "dashboard"
    assert _names(dash) <= _LOCKS
    assert instance.read(SLUG).state == instance.STATE_EMPTY
    carried = []
    for arcrel, fd in portability_bot_export.iter_bot_store_files(
        os.path.realpath(dst.mc), [(BOT.name, SLUG)]
    ):
        os.close(fd)
        carried.append(arcrel.as_posix())
    assert not [path for path in carried if "/dashboard/" in path]
    rows = _run(dst.snap_from(src), dst.mc)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "restored")


def test_a_way_back_that_fails_names_what_stays(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    _floor_monkeypatch.setattr(stores, "_record_state_ok", lambda _slug: False)
    _floor_monkeypatch.setattr(stores, "_move_back", lambda *_a: False, raising=False)
    notes: dict[str, list[str]] = {}
    rows = stores.install_bot_stores(snap, dst.mc, [BOT], allow_unpinned=UNPINNED_OK, notes=notes)
    assert rows[0] == PartOutcome(BOT.name, "dashboard", "page_not_rebuilt", "unreadable_record")
    assert f"members/{SLUG}/dashboard/versions" in " ".join(notes[BOT.name])


def test_versions_no_record_names_are_set_aside_and_named(
    world: tuple[_Source, _Import],
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    dash = dst.mc / "members" / SLUG / "dashboard"
    (dash / "versions").mkdir()
    (dash / "versions" / "9.json").write_text("old", encoding="utf-8")
    notes: dict[str, list[str]] = {}
    rows = stores.install_bot_stores(snap, dst.mc, [BOT], allow_unpinned=UNPINNED_OK, notes=notes)
    assert rows[0] == PartOutcome(BOT.name, "dashboard", "restored")
    [aside] = dash.glob("versions-set-aside-*")
    assert (aside / "9.json").read_text(encoding="utf-8") == "old"
    assert (dash / "instance.json").is_file() and not (dash / "versions" / "9.json").exists()
    assert aside.name in " ".join(notes[BOT.name])


def _on_record_lock(mp: pytest.MonkeyPatch, while_waiting: Callable[[], object]) -> None:
    """Run *while_waiting* once, right before the instance lock is first taken."""
    real = instance._locked
    fired: list[bool] = []

    def locked(directory: Path, **kwargs: Any) -> Any:
        if not fired and "lock_file" not in kwargs:
            fired.append(True)
            while_waiting()
        return real(directory, **kwargs)

    mp.setattr(instance, "_locked", locked)


def test_an_apply_that_lands_while_the_record_waits_for_its_lock_stays(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    dash = dst.mc / "members" / SLUG / "dashboard"
    applied: dict[str, bytes] = {}

    def apply() -> None:
        instance.adopt(SLUG, "fixture-board")
        applied.update(_tree(dash))

    _on_record_lock(_floor_monkeypatch, apply)
    rows = _run(snap, dst.mc)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "kept")
    assert applied and _tree(dash) == applied


@pytest.mark.parametrize("left", ["preview.json", "versions/1.json"])
def test_another_bots_folder_without_a_record_is_held(
    world: tuple[_Source, _Import], left: str
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    dash = dst.mc / "members" / SLUG / "dashboard"
    (dash / left).parent.mkdir(exist_ok=True)
    (dash / left).write_text("{}", encoding="utf-8")
    before = _tree(dash)
    rows = _run(snap, dst.mc, owned_slugs=NOT_OWNED)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "not_restored", HELD)
    assert _tree(dash) == before
    assert not os.path.lexists(dst.mc / "artifacts" / src.package)


def test_a_folder_filled_while_the_record_waits_for_its_lock_is_held(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    dash = dst.mc / "members" / SLUG / "dashboard"
    preview = dash / "preview.json"
    _on_record_lock(_floor_monkeypatch, lambda: preview.write_text("{}", encoding="utf-8"))
    rows = _run(snap, dst.mc, owned_slugs=NOT_OWNED)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "not_restored", HELD)
    assert not (dash / "instance.json").exists()


def test_another_bots_folder_counts_as_here_when_nothing_is_carried(
    world: tuple[_Source, _Import],
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    (dst.mc / "members" / SLUG / "dashboard" / "preview.json").write_text("{}", encoding="utf-8")
    rows = _not_carried(snap, dst.mc, NOT_OWNED)
    assert rows[0] == PartOutcome(BOT.name, "dashboard", "not_restored", HELD)


def test_the_record_step_takes_the_instance_lock_alone_and_never_nested(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    real = instance._locked
    held: list[str] = []
    taken: list[tuple[str, int]] = []

    @contextlib.contextmanager
    def tracked(directory: Path, **kwargs: Any) -> Any:
        name = kwargs.get("lock_file", instance._LOCK_FILE)
        taken.append((name, len(held)))
        held.append(name)
        try:
            with real(directory, **kwargs):
                yield
        finally:
            held.pop()

    _floor_monkeypatch.setattr(instance, "_locked", tracked)
    assert _run(snap, dst.mc)["dashboard"].status == "restored"
    # The record step and the page step, each alone; the import takes no save lock.
    assert len(taken) >= 2
    assert set(taken) == {(instance._LOCK_FILE, 0)}


def test_a_save_lock_alone_is_not_a_dashboard_here(world: tuple[_Source, _Import]) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    rows = _not_carried(snap, dst.mc, None)
    assert rows[0] == PartOutcome(BOT.name, "dashboard", "not_restored", "not_carried")


@pytest.mark.parametrize("by_path", [False, True])
def test_a_linked_dashboard_folder_of_this_bot_is_here_and_takes_nothing(
    world: tuple[_Source, _Import],
    tmp_path: Path,
    _floor_monkeypatch: pytest.MonkeyPatch,
    by_path: bool,
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    outside = tmp_path / "linked-dashboard"
    outside.mkdir()
    member = dst.mc / "members" / SLUG
    member.mkdir(parents=True)
    make_dir_link(member / "dashboard", outside)
    if by_path:
        # The way a platform that cannot pin directories takes.
        _floor_monkeypatch.setattr(stores, "_pinned_dir", _unpinned)
        _floor_monkeypatch.setattr(instance, "_can_pin", lambda: False)
    rows = _run(snap, dst.mc, owned_slugs=frozenset({SLUG}), allow_unpinned=by_path or UNPINNED_OK)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "kept")
    assert list(outside.iterdir()) == []
    assert not os.path.lexists(dst.mc / "artifacts" / src.package)

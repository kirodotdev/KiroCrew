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
    hold_files,
    requires_pinned_walk,
)

from conftest import make_dir_link
from kiro_crew import atomic_write, portability_bot_export
from kiro_crew import portability_bot_stores as stores
from kiro_crew.agent_panel import panel_dir
from kiro_crew.artifact_store import dashboard_package as dp
from kiro_crew.artifacts import ArtifactStore
from kiro_crew.atomic_write import rename_with_retry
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


def test_the_publish_and_the_record_step_each_hold_one_lock_and_never_both(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    real = instance._locked
    held: list[str] = []
    published_under: list[list[str]] = []
    publish = stores._publish_artifact

    def publishing(*args: Any) -> str:
        published_under.append(list(held))
        return publish(*args)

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
    _floor_monkeypatch.setattr(stores, "_publish_artifact", publishing)
    assert _run(snap, dst.mc)["dashboard"].status == "restored"
    # The package goes in under the lock a dashboard save holds; the record step and
    # the page step come after it, under the instance's. No step holds both.
    save = instance._PACKAGE_SAVE_LOCK_FILE
    assert published_under == [[save]]
    assert taken[0] == (save, 0) and len(taken) >= 3
    assert set(taken[1:]) == {(instance._LOCK_FILE, 0)}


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


@pytest.mark.parametrize("by_path", [False, True])
@pytest.mark.parametrize(
    ("linked", "row"),
    [
        # A folder that is a link reads as one with no record, so nothing is restored.
        ("before the import", ("kept", "")),
        # The publish takes the lock a dashboard save holds, which refuses a link.
        ("before the publish", ("page_not_rebuilt", "write_failed")),
    ],
)
def test_a_kept_record_behind_a_link_brings_no_package_and_nothing_lands_there(
    world: tuple[_Source, _Import],
    tmp_path: Path,
    _floor_monkeypatch: pytest.MonkeyPatch,
    linked: str,
    row: tuple[str, str],
    by_path: bool,
) -> None:
    src, dst = world
    _run(dst.snap_from(src), dst.mc)
    package = dst.mc / "artifacts" / src.package
    shutil.rmtree(package)
    dash = dst.mc / "members" / SLUG / "dashboard"
    outside = tmp_path / "linked-dashboard"
    left: dict[str, bytes] = {}

    def link() -> None:
        # Without the lock files of the first import, so that a new one would show.
        for name in _LOCKS:
            (dash / name).unlink(missing_ok=True)
        shutil.move(str(dash), str(outside))
        make_dir_link(dash, outside)
        left.update(_tree(outside))

    snap = dst.snap_from(src)
    if linked == "before the import":
        link()
    else:
        _saved_before_the_publish(_floor_monkeypatch, link)
    if by_path:
        # The way a platform that cannot pin directories takes.
        _floor_monkeypatch.setattr(stores, "_pinned_dir", _unpinned)
        _floor_monkeypatch.setattr(instance, "_can_pin", lambda: False)
    rows = _run(snap, dst.mc, owned_slugs=OWNED, allow_unpinned=by_path or UNPINNED_OK)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", *row)
    assert "instance.json" in left and _tree(outside) == left
    assert not os.path.lexists(package)


# -- the package is counted again behind its own publish ---------------------------


def _saved_before_the_publish(mp: pytest.MonkeyPatch, save: Callable[[], object]) -> None:
    """Run *save* once: after the library was read for the package, before its publish."""
    real = stores._check_staged_artifact
    pending = [save]

    def checking(*args: Any, **kwargs: Any) -> Any:
        checked = real(*args, **kwargs)
        if pending:
            pending.pop()()
        return checked

    mp.setattr(stores, "_check_staged_artifact", checking)


@pytest.mark.parametrize(
    ("bound_to", "cap", "reason"),
    [
        # The library is one short of its limit, and the save takes the last place.
        ("crewmate:third", 2, "unreadable_record"),
        # This Bot's own first save, under another package name.
        (f"crewmate:{SLUG}", dp.MAX_BINDING_SCAN, "another_package_of_this_bot"),
    ],
)
def test_a_dashboard_saved_while_a_package_goes_in_keeps_its_place(
    world: tuple[_Source, _Import],
    _floor_monkeypatch: pytest.MonkeyPatch,
    bound_to: str,
    cap: int,
    reason: str,
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    other = _save_other_package(dst.mc, "crewmate:other")
    _floor_monkeypatch.setattr(dp, "MAX_BINDING_SCAN", cap)
    saved: list[str] = []
    _saved_before_the_publish(
        _floor_monkeypatch, lambda: saved.append(_save_other_package(dst.mc, bound_to))
    )
    rows = _run(snap, dst.mc)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "page_not_rebuilt", reason)
    assert _record_installed(dst.mc)
    # Ours left again; both of theirs stay, and each of those Bots can still save.
    assert not os.path.lexists(dst.mc / "artifacts" / src.package)
    here = ArtifactStore(dst.mc / "artifacts")
    assert dp.resolve_bound_slug("crewmate:other", store=here) == other
    assert dp.resolve_bound_slug(bound_to, store=here) == saved[0]


def _second_read_fails(
    mp: pytest.MonkeyPatch, meanwhile: Callable[[], object] = lambda: None
) -> None:
    """The read of the library behind the publish raises, right after *meanwhile*."""
    real = dp.scan_bound_dashboards
    reads: list[None] = []

    def scan(store: Any = None) -> dp.BoundScan:
        reads.append(None)
        if len(reads) == 2:
            meanwhile()
            raise OSError(5, "Input/output error")
        return real(store)

    mp.setattr(dp, "scan_bound_dashboards", scan)


def test_a_package_whose_second_count_fails_is_taken_back(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _second_read_fails(_floor_monkeypatch)
    moved_under: list[tuple[bool, bool]] = []
    move = stores._move_back
    save_lock = dst.mc / "members" / SLUG / "dashboard" / instance._PACKAGE_SAVE_LOCK_FILE

    def moving(mc: Path, *args: Any) -> bool:
        moved_under.append((ArtifactStore(mc / "artifacts")._lock.locked(), save_lock.is_file()))
        return move(mc, *args)

    _floor_monkeypatch.setattr(stores, "_move_back", moving)
    rows = _run(snap, dst.mc)
    assert rows["dashboard"] == PartOutcome(
        BOT.name, "dashboard", "page_not_rebuilt", "unreadable_record"
    )
    assert _record_installed(dst.mc)
    assert not os.path.lexists(dst.mc / "artifacts" / src.package)
    # Checked and moved under the store's lock, inside the save lock.
    assert moved_under == [(True, True)]


def _names_the_package_that_stays(notes: dict[str, list[str]], package: str) -> None:
    [line] = notes[BOT.name]
    assert f"artifacts/{package} stays in place" in line and "delete it" in line


def test_a_package_that_cannot_be_moved_back_is_named_under_its_bot(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    # A file of the package held open on Windows refuses the move. The library then
    # holds two packages of this Bot, and the user has to delete one.
    src, dst = world
    snap = dst.snap_from(src)
    _saved_before_the_publish(
        _floor_monkeypatch, lambda: _save_other_package(dst.mc, f"crewmate:{SLUG}")
    )
    _floor_monkeypatch.setattr(stores, "_move_back", lambda *_args: False)
    notes: dict[str, list[str]] = {}
    rows = stores.install_bot_stores(snap, dst.mc, [BOT], allow_unpinned=UNPINNED_OK, notes=notes)
    assert rows[0] == PartOutcome(
        BOT.name, "dashboard", "page_not_rebuilt", "another_package_of_this_bot"
    )
    assert os.path.lexists(dst.mc / "artifacts" / src.package)
    _names_the_package_that_stays(notes, src.package)


@pytest.mark.parametrize("change", ["edited", "replaced"])
def test_a_package_that_is_no_longer_what_was_published_stays(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    # Taken back only as it went in: the same folder with the same bytes.
    src, dst = world
    snap = dst.snap_from(src)
    here = dst.mc / "artifacts" / src.package
    left: dict[str, bytes] = {}

    def meanwhile() -> None:
        if change == "edited":
            with (here / "current.html").open("ab") as page:
                page.write(b"\n")
        else:
            aside = here.with_name("theirs")
            shutil.copytree(here, aside)
            shutil.rmtree(here)
            rename_with_retry(aside, here)
        left.update(_tree(here))

    _second_read_fails(_floor_monkeypatch, meanwhile)
    notes: dict[str, list[str]] = {}
    rows = stores.install_bot_stores(snap, dst.mc, [BOT], allow_unpinned=UNPINNED_OK, notes=notes)
    assert rows[0] == PartOutcome(BOT.name, "dashboard", "page_not_rebuilt", "unreadable_record")
    assert left and _tree(here) == left
    _names_the_package_that_stays(notes, src.package)


# -- another program holds the import's files (Windows) -----------------------------


def test_a_bot_comes_over_whole_while_each_of_its_files_is_held_for_a_moment(
    world: tuple[_Source, _Import], _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    member = dst.mc / "members" / SLUG

    def only(path: Path) -> bool:
        return member in path.parents or stores.STAGE_DIRNAME in str(path)

    tried = hold_files(_floor_monkeypatch, times=2, only=only)
    rows = _run(snap, dst.mc, allow_unpinned=True)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "restored")
    assert rows["briefing"] == PartOutcome(BOT.name, "briefing", "restored")
    files = [*member.glob("*.*"), *(member / "dashboard").glob("*.json")]
    assert {f.name for f in files} == {*stores.BRIEFING_FILES, "history.json", "instance.json"}
    # Each was refused twice, went in at the third try and has the one name.
    assert {tried["rename", str(f)] for f in files} == {3}
    assert {f.stat().st_nlink for f in files} == {1}


@pytest.mark.parametrize("held", ["staged", "published", "versions"])
def test_a_file_held_for_good_ends_the_part_at_the_bound_with_nothing_half_in(
    world: tuple[_Source, _Import],
    _floor_monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    held: str,
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    dash = dst.mc / "members" / SLUG / "dashboard"

    def only(path: Path) -> bool:
        if held == "staged":
            return path.name == "instance.json" and stores.STAGE_DIRNAME in str(path)
        return path == dash / ("instance.json" if held == "published" else "versions")

    tried = hold_files(_floor_monkeypatch, times=10**6, only=only)
    rows = _run(snap, dst.mc, allow_unpinned=True)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "not_restored", "write_failed")
    assert rows["briefing"] == PartOutcome(BOT.name, "briefing", "restored")
    assert set(tried.values()) == {atomic_write._REPLACE_MAX_ATTEMPTS}
    assert not dash.exists() or _names(dash) <= _LOCKS
    assert f"{SLUG!r}'s dashboard was not" in caplog.text and "Access is denied" in caplog.text


# -- a stopped import leaves no torn record ----------------------------------------


class _Stopped(BaseException):
    """The process ended: nothing after it runs, no rollback either."""


def _stop_with_half_the_record_on_disk(mp: pytest.MonkeyPatch, dash: Path) -> None:
    """End the import at the first sync of the record's file, half of its bytes there."""
    real = os.fsync

    def stop(*_args: object, **_kwargs: object) -> None:
        raise _Stopped

    def fsync(fd: int) -> None:
        st = os.fstat(fd)
        with os.scandir(dash) if dash.is_dir() else contextlib.nullcontext([]) as entries:
            names = {e.name: e.inode() for e in entries if e.is_file(follow_symlinks=False)}
        # The history goes in before the record, so the next file is the record.
        history = names.pop("history.json", None)
        if history is not None and st.st_ino in names.values() and st.st_size:
            os.ftruncate(fd, st.st_size // 2)
            for name in ("unlink", "rename", "replace", "rmdir", "link"):
                mp.setattr(os, name, stop)
            stop()
        real(fd)

    mp.setattr(os, "fsync", fsync)


def test_an_import_that_stops_while_it_writes_the_record_is_repaired_by_the_next(
    world: tuple[_Source, _Import],
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    dash = dst.mc / "members" / SLUG / "dashboard"
    with pytest.MonkeyPatch.context() as until_the_stop:
        _stop_with_half_the_record_on_disk(until_the_stop, dash)
        with pytest.raises(_Stopped):
            _run(snap, dst.mc)
    # The Bot is this install's now, so the retry judges the folder as its own.
    rows = _run(dst.snap_from(src), dst.mc, owned_slugs=OWNED)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "restored")
    assert instance.read(SLUG).package_slug == src.package
    assert _page_snapshots() == [f"{SLUG}.dashboard-page.{src.digest}.json"]
    assert not [name for name in _names(dash) if ".publish-" in name]


#: A name ``_publish_file`` and ``_rename_noreplace`` stage under, without its first part.
_HIDDEN = ".publish-" + "0" * 16


@requires_pinned_walk
def test_what_a_stopped_import_left_hidden_goes_and_holds_no_new_bots_folder(
    world: tuple[_Source, _Import],
) -> None:
    src, dst = world
    snap = dst.snap_from(src)
    _save_lock_on_the_destination()
    member = dst.mc / "members" / SLUG
    dash = member / "dashboard"
    (dash / f".history.json{_HIDDEN}").write_bytes(b'{"half')
    (dash / f".versions{_HIDDEN}").mkdir()
    (dash / f".versions{_HIDDEN}" / "1.json").write_bytes(b"{}")
    (member / f".briefing.md{_HIDDEN}").write_bytes(b"# ha")
    (member / ".briefing.md.publish-notes").write_bytes(b"theirs")
    rows = _run(snap, dst.mc, owned_slugs=NOT_OWNED)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "restored")
    assert rows["briefing"] == PartOutcome(BOT.name, "briefing", "restored")
    hidden = {name for name in _names(member) | _names(dash) if ".publish-" in name}
    assert hidden == {".briefing.md.publish-notes"}


@requires_pinned_walk
def test_the_second_name_a_stop_left_goes_so_an_export_carries_the_file(
    world: tuple[_Source, _Import],
) -> None:
    # A stop between the link and the removal of the staged name leaves the record whole
    # with two names, and an export leaves out a file that has a second one.
    src, dst = world
    _run(dst.snap_from(src), dst.mc)
    record = dst.mc / "members" / SLUG / "dashboard" / "instance.json"
    os.link(record, record.with_name(f".instance.json{_HIDDEN}"))
    rows = _run(dst.snap_from(src), dst.mc, owned_slugs=OWNED)
    assert rows["dashboard"] == PartOutcome(BOT.name, "dashboard", "kept")
    assert record.stat().st_nlink == 1

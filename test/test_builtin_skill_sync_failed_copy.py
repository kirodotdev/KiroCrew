"""Builtin-skill sync: a failed copy costs only that skill, and a copy is on disk first.

The copy is staged in a private sibling and published with one rename, so a
failure leaves no half tree at the skill's name, keeps an installed copy it was
updating, never touches a concurrent save there, and never removes another
sync's stage.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import test_builtin_skill_sync_safety as _sync_safety

from kiro_crew import skills as skills_mod
from kiro_crew.apps import tree_sync
from kiro_crew.skills import _ensure_builtin_skills

# The packaged-root and skills-base fixtures are shared with the main suite.
builtin_root = _sync_safety.builtin_root
base = _sync_safety.base
_make_skill = _sync_safety._make_skill
_switch_off = _sync_safety._switch_off
_inject_on_trigger_off = _sync_safety._inject_on_trigger_off
_ship_version = _sync_safety._ship_version


class TestFailedCopy:
    def test_failed_copy_costs_only_that_skill(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A copy that fails with an ordinary OSError (full disk, permission,
        # over-long path) is logged and skipped; the sync still installs every
        # other packaged skill instead of raising out half-way.
        import errno

        for name in ("alpha", "broken", "omega"):
            _make_skill(builtin_root, name, f"{name} body")
        real_copytree = skills_mod.shutil.copytree

        def _full_disk(src_arg: object, dst_arg: object, **kw: object) -> object:
            if Path(str(src_arg)).name == "broken":
                raise OSError(errno.ENOSPC, "No space left on device")
            return real_copytree(str(src_arg), str(dst_arg), **kw)

        monkeypatch.setattr(skills_mod.shutil, "copytree", _full_disk)
        _ensure_builtin_skills(base)

        assert (base / "alpha" / "SKILL.md").is_file()
        assert (base / "omega" / "SKILL.md").is_file()
        assert not (base / "broken").exists()

    def test_failed_update_keeps_the_installed_copy_and_its_opt_out(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # An update whose copy fails must leave the installed copy at its
        # name: an empty name would make the next sync install the packaged
        # SKILL.md with no opt-out left to read, reverting the switch.
        import errno

        src = _make_skill(builtin_root, "helper", "v1", {"scripts/run.py": "x"})
        _ensure_builtin_skills(base)
        _switch_off(base / "helper")
        _ship_version(src, "v2")
        real_copytree = skills_mod.shutil.copytree

        def _full_disk(src_arg: object, dst_arg: object, **kw: object) -> object:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(skills_mod.shutil, "copytree", _full_disk)
        assert _ensure_builtin_skills(base) == []

        assert (base / "helper" / "SKILL.md").is_file()
        installed = (base / "helper" / "SKILL.md").read_text(encoding="utf-8")
        assert "v1" in installed and "v2 body" not in installed
        assert _inject_on_trigger_off(base / "helper")
        assert (base / "helper" / "scripts" / "run.py").is_file()
        for leftover in ("user-backup", "sync-claim", "superseded", "sync-stage"):
            assert not list(base.glob(f".helper.{leftover}*")), leftover

        monkeypatch.setattr(skills_mod.shutil, "copytree", real_copytree)
        assert _ensure_builtin_skills(base) == []

        installed = (base / "helper" / "SKILL.md").read_text(encoding="utf-8")
        assert "v2 body" in installed
        assert _inject_on_trigger_off(base / "helper")

    def test_failed_update_sets_an_edited_copy_aside_only_once_replaced(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A failed copy puts a locally edited copy back at its name instead
        # of reporting it set aside; the sync that installs the packaged copy
        # sets it aside and reports it.
        import errno

        src = _make_skill(builtin_root, "helper", "v1", {"scripts/run.py": "x"})
        _ensure_builtin_skills(base)
        (base / "helper" / "scripts" / "run.py").write_text("edited", encoding="utf-8")
        _ship_version(src, "v2")
        real_copytree = skills_mod.shutil.copytree

        def _full_disk(src_arg: object, dst_arg: object, **kw: object) -> object:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(skills_mod.shutil, "copytree", _full_disk)
        assert _ensure_builtin_skills(base) == []
        assert (base / "helper" / "scripts" / "run.py").read_text(encoding="utf-8") == "edited"

        monkeypatch.setattr(skills_mod.shutil, "copytree", real_copytree)
        assert _ensure_builtin_skills(base) == [("helper", base / ".helper.user-backup")]
        assert "v2 body" in (base / "helper" / "SKILL.md").read_text(encoding="utf-8")
        backup_run = base / ".helper.user-backup" / "scripts" / "run.py"
        assert backup_run.read_text(encoding="utf-8") == "edited"

    def test_partial_copy_does_not_retire_relocated_flat_skill(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A copy that fails after writing SKILL.md must not leave that partial
        # tree at the skill's name: there it would count as an installed
        # relocation target (quarantining the complete flat copy) and read as
        # up to date, so the next sync would never retry the install.
        import errno

        monkeypatch.setattr(skills_mod, "_RELOCATED_SKILLS", {"old-flat": "fam/new"})
        _make_skill(builtin_root / "fam", "new", "new body", {"scripts/run.py": "x"})
        _make_skill(base, "old-flat", "complete old skill")
        real_copytree = skills_mod.shutil.copytree

        def _partial(src_arg: object, dst_arg: object, **kw: object) -> object:
            dst = Path(str(dst_arg))
            dst.mkdir(parents=True)
            (dst / "SKILL.md").write_bytes((Path(str(src_arg)) / "SKILL.md").read_bytes())
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(skills_mod.shutil, "copytree", _partial)
        _ensure_builtin_skills(base)
        _ensure_builtin_skills(base)

        assert (base / "old-flat" / "SKILL.md").is_file()
        assert not (base / "fam" / "new").exists()
        # A copy that fails on every sync leaves nothing behind, hidden or not.
        assert [p.name for p in (base / "fam").iterdir()] == []

        monkeypatch.setattr(skills_mod.shutil, "copytree", real_copytree)
        _ensure_builtin_skills(base)

        assert (base / "fam" / "new" / "scripts" / "run.py").is_file()

    def test_failed_copy_never_touches_the_live_skill_name(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A save that lands at the skill's live name while the sync's copy is
        # failing is not this sync's output and must survive the cleanup.
        import errno

        _make_skill(builtin_root, "helper", "packaged", {"scripts/run.py": "x"})

        def _fail_after_save(src_arg: object, dst_arg: object, **kw: object) -> object:
            _make_skill(base, "helper", "USER saved edit")
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(skills_mod.shutil, "copytree", _fail_after_save)
        _ensure_builtin_skills(base)

        assert "USER saved edit" in (base / "helper" / "SKILL.md").read_text(encoding="utf-8")
        assert not list(base.glob(".helper.sync-stage*"))

    def test_rival_sync_stage_is_never_removed(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Another process syncing the same home creates its own stage while
        # this sync is choosing one. This sync must neither copy into nor
        # remove that stage, and still installs the skill itself.
        _make_skill(builtin_root, "helper", "packaged")
        rival = base / ".helper.sync-stage"
        real_copytree = skills_mod.shutil.copytree

        def _rival_appears(src_arg: object, dst_arg: object, **kw: object) -> object:
            if not rival.exists():
                rival.mkdir(parents=True)
                (rival / "in-progress.txt").write_text("rival", encoding="utf-8")
            return real_copytree(str(src_arg), str(dst_arg), **kw)

        monkeypatch.setattr(skills_mod.shutil, "copytree", _rival_appears)
        _ensure_builtin_skills(base)

        assert (rival / "in-progress.txt").read_text(encoding="utf-8") == "rival"
        assert "packaged" in (base / "helper" / "SKILL.md").read_text(encoding="utf-8")

    def test_publish_never_replaces_a_racer_empty_destination(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A plain POSIX rename replaces an EMPTY directory, so a racer that
        # creates the destination just before the publish would lose it. The
        # racer runs at whichever seam precedes the publish: the old
        # check-then-rename's existence check, or the no-replace publish.
        import importlib
        import os

        _make_skill(builtin_root, "helper", "packaged")
        racer = base / "helper"
        seen: list[int] = []

        def _race() -> None:
            if not seen:
                racer.mkdir()
                seen.append(racer.stat().st_ino)

        real_lexists = os.path.lexists

        def _lexists(path: object) -> bool:
            result = real_lexists(path)  # type: ignore[arg-type]
            if Path(str(path)) == racer and not result:
                _race()
            return result

        monkeypatch.setattr(os.path, "lexists", _lexists)
        sync_mod = importlib.import_module("kiro_crew.skills_builtin_sync")
        real_publish = getattr(sync_mod, "publish_dir_noreplace", None)
        if real_publish is not None:

            def _publish(src: object, dst: object) -> None:
                _race()
                real_publish(src, dst)

            monkeypatch.setattr(sync_mod, "publish_dir_noreplace", _publish)
        _ensure_builtin_skills(base)

        assert seen, "the racer never ran"
        assert racer.is_dir() and racer.stat().st_ino == seen[0]
        assert not (racer / "SKILL.md").exists()
        assert not list(base.glob(".helper.sync-stage*"))


class TestOnDiskBeforeItsName:
    def test_every_file_is_synced_before_the_skill_gets_its_name(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A rename keeps a file's identity, so a synced file is known by it afterwards.
        src = _make_skill(builtin_root, "helper", "v1", {"scripts/run.py": "x", "a/b.md": "y"})
        synced: set[tuple[int, int]] = set()
        named_early: list[str] = []
        real_sync = tree_sync._sync_file

        def _spy(path: str) -> None:
            real_sync(path)
            st = os.stat(path)
            synced.add((st.st_dev, st.st_ino))
            if Path(path).is_relative_to(base / "helper"):
                named_early.append(path)

        monkeypatch.setattr(tree_sync, "_sync_file", _spy)

        for body in ("v1", "v2"):
            if body == "v2":
                _ship_version(src, body)
            synced.clear()
            _ensure_builtin_skills(base)

            assert body in (base / "helper" / "SKILL.md").read_text(encoding="utf-8")
            for rel in ("SKILL.md", "scripts/run.py", "a/b.md"):
                st = os.stat(base / "helper" / rel)
                assert (st.st_dev, st.st_ino) in synced, f"{body}: {rel}"
        assert named_early == []

    def test_a_start_with_nothing_to_copy_syncs_nothing(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _make_skill(builtin_root, "helper", "v1", {"scripts/run.py": "x"})
        _ensure_builtin_skills(base)
        synced: list[str] = []
        monkeypatch.setattr(tree_sync, "_sync_file", synced.append)

        _ensure_builtin_skills(base)

        assert synced == []

    def test_a_disk_that_refuses_the_write_keeps_the_installed_copy(
        self, builtin_root: Path, base: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import errno

        src = _make_skill(builtin_root, "helper", "v1", {"scripts/run.py": "x"})
        _ensure_builtin_skills(base)
        _ship_version(src, "v2")
        real_sync = tree_sync._sync_file

        def _refuse(path: str) -> None:
            if Path(path).name == "run.py":
                raise OSError(errno.EIO, "disk refused the write")
            real_sync(path)

        monkeypatch.setattr(tree_sync, "_sync_file", _refuse)
        assert _ensure_builtin_skills(base) == []

        assert "v1" in (base / "helper" / "SKILL.md").read_text(encoding="utf-8")
        assert not list(base.glob(".helper.sync-stage*"))

        monkeypatch.setattr(tree_sync, "_sync_file", real_sync)
        assert _ensure_builtin_skills(base) == []
        assert "v2 body" in (base / "helper" / "SKILL.md").read_text(encoding="utf-8")

"""A deploy skill's "Inject full content on match" switch survives a gateway start."""

from __future__ import annotations

import errno
import logging
import os
import shutil
from pathlib import Path

import pytest

from kiro_crew import atomic_write, deploy, platform_compat, skills
from kiro_crew import skills_builtin_sync as builtin_sync
from kiro_crew import snapshot_components

PACKAGED = "---\nname: artifact-deploy\ndescription: d\n---\nbody {}\n"
SWITCHED_OFF = PACKAGED.replace("---\nbody", "inject_on_trigger: false\n---\nbody")


@pytest.fixture(params=[False, True], ids=["posix", "windows"])
def copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request) -> Path:  # type: ignore[no-untyped-def]
    """An installed copy one release behind the package, switched off as the dashboard does."""
    packaged = tmp_path / "packaged" / "artifact-deploy"
    (packaged / "scripts").mkdir(parents=True)
    (packaged / "SKILL.md").write_text(PACKAGED.format(1), encoding="utf-8", newline="")
    (packaged / "obsolete.txt").write_text("old", encoding="utf-8")
    (packaged / "scripts" / "deploy.txt").write_text("old", encoding="utf-8")
    home = tmp_path / "home"
    monkeypatch.setattr(deploy, "config_dir", lambda: home)
    monkeypatch.setattr(deploy, "_SKILLS_DIR", packaged.parent)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", request.param)
    deploy._register_core_skills()
    installed = home / "skills" / "artifact-deploy"
    _switch(installed, on=False)
    (packaged / "SKILL.md").write_text(PACKAGED.format(2), encoding="utf-8", newline="")
    (packaged / "Added").mkdir()
    (packaged / "Added" / "current.txt").write_text("new", encoding="utf-8")
    (packaged / "scripts" / "deploy.txt").write_text("new", encoding="utf-8")
    (packaged / "obsolete.txt").unlink()
    return installed


def _switch(copy: Path, *, on: bool) -> None:
    loader = skills.SkillsLoader(skills_path=copy.parent, install_builtins=False)
    assert loader.set_inject_on_trigger(copy.name, on)


def _skill_md(copy: Path) -> str:
    return (copy / "SKILL.md").read_bytes().decode("utf-8")


def _files(copy: Path) -> dict[str, bytes]:
    return {
        path.relative_to(copy).as_posix(): path.read_bytes()
        for path in copy.rglob("*")
        if path.is_file()
    }


def _assert_refreshed(copy: Path) -> None:
    assert _skill_md(copy) == SWITCHED_OFF.format(2)
    assert (copy / "Added" / "current.txt").read_text(encoding="utf-8") == "new"
    assert (copy / "scripts" / "deploy.txt").read_text(encoding="utf-8") == "new"
    assert (copy / "obsolete.txt").read_text(encoding="utf-8") == "old"
    assert (copy / deploy._MANAGED_MARKER).is_file()
    assert sorted(os.listdir(copy.parent)) == [".inject-switch.lock", copy.name]
    assert snapshot_components._is_host_local(("skills", ".inject-switch.lock"))


def _warnings(caplog: pytest.LogCaptureFixture, copy: Path) -> int:
    """The refresh warnings that name this test's own copy."""
    return sum(
        row.name == deploy.logger.name
        and row.getMessage().startswith("Did not refresh")
        and str(copy.parent) in row.getMessage()
        for row in caplog.records
    )


def test_each_atomic_write_can_be_the_next_step_after_a_stop(
    copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_atomic_write, real_copytree = atomic_write.atomic_write, shutil.copytree
    stops: list[tuple[str, Path]] = []

    def _write(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        target = Path(path)
        if copy in target.parents:
            home = tmp_path / f"stop-{len(stops)}"
            real_copytree(copy.parent.parent, home)
            stops.append((target.relative_to(copy).as_posix(), home))
        return real_atomic_write(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(atomic_write, "atomic_write", _write)
        deploy._register_core_skills()
    assert [name for name, _home in stops] == [
        "SKILL.md",
        "Added/current.txt",
        "scripts/deploy.txt",
    ]
    for _name, home in stops:
        stopped = home / "skills" / copy.name
        assert _skill_md(stopped) in (SWITCHED_OFF.format(1), SWITCHED_OFF.format(2))
        assert {"SKILL.md", "obsolete.txt", "scripts/deploy.txt"} <= set(_files(stopped))
        monkeypatch.setattr(deploy, "config_dir", lambda home=home: home)
        deploy._register_core_skills()
        _assert_refreshed(stopped)


@pytest.mark.parametrize("failure", ["read", "carry"])
def test_an_uncertain_switch_keeps_the_copy_and_a_restore_reports_it(
    copy: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: str,
) -> None:
    if failure == "read":
        (copy / "SKILL.md").write_bytes(SWITCHED_OFF.format(1).encode() + b"\xff")
    else:
        monkeypatch.setattr(builtin_sync, "_carried_skill_md", lambda _path: None)
    before = _files(copy)
    with caplog.at_level(logging.WARNING, logger=deploy.logger.name):
        deploy._register_core_skills()
    assert _files(copy) == before
    assert _warnings(caplog, copy) == 1
    with pytest.raises(OSError, match=r"could not (read its SKILL\.md|carry)"):
        deploy._register_core_skills(only=copy.name)
    assert _files(copy) == before


def test_a_missing_skill_file_reinstalls_the_packaged_copy(copy: Path) -> None:
    (copy / "SKILL.md").unlink()
    deploy._register_core_skills()
    assert _skill_md(copy) == PACKAGED.format(2)
    assert (copy / deploy._MANAGED_MARKER).is_file()


def test_a_bom_before_the_frontmatter_keeps_the_switch_off(copy: Path) -> None:
    skill_file = copy / "SKILL.md"
    skill_file.write_bytes(b"\xef\xbb\xbf" + skill_file.read_bytes())
    deploy._register_core_skills()
    _assert_refreshed(copy)


def test_a_failed_non_skill_write_keeps_every_old_file_and_retries(
    copy: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real_atomic_write = atomic_write.atomic_write
    before = _files(copy)

    def _full(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if Path(path).name == "current.txt":
            raise OSError(errno.ENOSPC, "disk full")
        return real_atomic_write(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(atomic_write, "atomic_write", _full)
        with caplog.at_level(logging.WARNING, logger=deploy.logger.name):
            deploy._register_core_skills()
    after = _files(copy)
    assert set(before) <= set(after)
    assert all(after[name] == data for name, data in before.items() if name != "SKILL.md")
    assert _skill_md(copy) == SWITCHED_OFF.format(2)
    assert _warnings(caplog, copy) == 1
    deploy._register_core_skills()
    _assert_refreshed(copy)


def test_a_linked_subfolder_is_refused_and_its_target_is_untouched(
    copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    shutil.rmtree(copy / "scripts")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "sentinel").write_text("mine", encoding="utf-8")
    try:
        with monkeypatch.context() as patch:
            patch.setattr(platform_compat, "IS_WINDOWS", os.name == "nt")
            platform_compat.symlink_or_junction(str(outside), str(copy / "scripts"))
    except (NotImplementedError, OSError):
        pytest.skip("this OS refused the test link")
    with caplog.at_level(logging.WARNING, logger=deploy.logger.name):
        deploy._register_core_skills()
    assert _warnings(caplog, copy) == 1
    assert _skill_md(copy) == SWITCHED_OFF.format(2)
    assert os.listdir(outside) == ["sentinel"]


def test_an_unreadable_packaged_folder_writes_nothing(
    copy: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    before, real_walk = _files(copy), os.walk

    def _walk(top, *args, **kwargs):  # type: ignore[no-untyped-def]
        if Path(top) == deploy._SKILLS_DIR / copy.name:
            kwargs.get("onerror", lambda _exc: None)(PermissionError("unreadable"))
        return real_walk(top, *args, **kwargs)

    monkeypatch.setattr(os, "walk", _walk)
    with caplog.at_level(logging.WARNING, logger=deploy.logger.name):
        deploy._register_core_skills()
    assert (_files(copy), _warnings(caplog, copy)) == (before, 1)


def test_a_folder_put_at_the_name_part_way_is_not_written(
    copy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write, moved = atomic_write.atomic_write, tmp_path / "managed"

    def _write(path, *args, **kwargs):  # type: ignore[no-untyped-def]
        real_write(path, *args, **kwargs)
        if os.name == "nt":
            with pytest.raises(PermissionError):
                copy.rename(moved)  # rename-ok: a foreign writer racing the refresh
        elif not moved.exists():
            copy.rename(moved)  # rename-ok: a foreign writer racing the refresh
            copy.mkdir()
            (copy / "mine.txt").write_text("mine", encoding="utf-8")

    monkeypatch.setattr(atomic_write, "atomic_write", _write)
    deploy._register_core_skills()
    if os.name != "nt":
        assert _files(copy) == {"mine.txt": b"mine"}


def test_a_toggle_write_failure_raises(copy, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    # Closing no file at all is the shortest call that raises a real OSError.
    monkeypatch.setattr(skills, "atomic_write", lambda *_a, **_kw: os.close(-1))
    loader = skills.SkillsLoader(skills_path=copy.parent, install_builtins=False)
    with pytest.raises(OSError):
        loader.set_inject_on_trigger(copy.name, True)


@pytest.mark.parametrize("on", [True, False])
def test_a_start_and_the_dashboard_never_change_the_switch_at_once(
    copy: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, on: bool
) -> None:
    _switch(copy, on=on)
    missing = copy.with_name("deploy-web")
    shutil.copytree(deploy._SKILLS_DIR / copy.name, deploy._SKILLS_DIR / missing.name)
    real_lock, real_read = platform_compat.file_lock, builtin_sync._dest_opted_out_of_injection
    monkeypatch.setattr(platform_compat, "file_lock", lambda fd, **_kw: real_lock(fd, wait=False))
    before = _files(copy)

    def _read(dest: Path) -> bool | None:
        with pytest.raises(AssertionError):
            _switch(copy, on=not on)
        return real_read(dest)

    monkeypatch.setattr(builtin_sync, "_dest_opted_out_of_injection", _read)
    with builtin_sync.inject_switch_lock(copy.parent):
        deploy._register_core_skills()
        with pytest.raises(OSError):
            deploy._register_core_skills(only=copy.name)
    assert (_files(copy), _warnings(caplog, copy), missing.exists()) == (before, 1, False)
    deploy._register_core_skills()
    assert _skill_md(copy) == (PACKAGED if on else SWITCHED_OFF).format(2)
    assert missing.exists()

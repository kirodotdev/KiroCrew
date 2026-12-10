"""Branch coverage for the start-up seal resolvers in ``sandbox_startup_seals``.

Each test points the resolvers at a temporary tree, so nothing here reads or creates
anything under the real home or site-packages.
"""

from __future__ import annotations

import os
import site
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox_startup_seals as seals
from kiro_crew.testing.links import make_dir_link


@pytest.fixture(autouse=True)
def _fresh_caches():
    """The resolvers cache per process; clear before and after so no test leaks."""
    cached = (
        seals._resolved_startup_surface_targets,
        seals._resolved_site_package_dir_targets,
        seals._resolved_gateway_site_targets,
    )
    for fn in cached:
        fn.cache_clear()
    yield
    for fn in cached:
        fn.cache_clear()


def test_pth_listing_keeps_only_existing_pth_files(tmp_path):
    site_dir = tmp_path / "site"
    site_dir.mkdir()
    (site_dir / "b.pth").write_text("x")
    (site_dir / "a.pth").write_text("x")
    (site_dir / "notes.txt").write_text("x")
    found = seals._existing_pth_files(("", str(tmp_path / "missing"), str(site_dir)))
    assert found == [str(site_dir / "a.pth"), str(site_dir / "b.pth")]


def test_gateway_site_dirs_survive_a_failing_site_lookup(monkeypatch):
    def boom():
        raise RuntimeError("no site")

    monkeypatch.setattr(site, "getsitepackages", boom)
    monkeypatch.setattr(site, "ENABLE_USER_SITE", False)
    assert seals._gateway_site_dirs() == []


def test_gateway_site_dirs_add_the_user_site_only_when_enabled(monkeypatch, tmp_path):
    main_dir = str(tmp_path / "main")
    user_dir = str(tmp_path / "user")
    monkeypatch.setattr(site, "getsitepackages", lambda: [main_dir, main_dir])
    monkeypatch.setattr(site, "getusersitepackages", lambda: user_dir)
    monkeypatch.setattr(site, "ENABLE_USER_SITE", True)
    assert seals._gateway_site_dirs() == [main_dir, user_dir]
    monkeypatch.setattr(site, "ENABLE_USER_SITE", False)
    assert seals._gateway_site_dirs() == [main_dir]


def test_startup_targets_name_existing_files_and_their_real_paths(monkeypatch, tmp_path):
    prefix = tmp_path / "venv"
    bin_dir = prefix / "bin"
    site_dir = prefix / "lib" / "site-packages"
    home = tmp_path / "home"
    local_bin = home / ".local" / "bin"
    for d in (bin_dir, site_dir, local_bin):
        d.mkdir(parents=True)
    (prefix / "pyvenv.cfg").write_text("home = /x")
    (site_dir / "sitecustomize.py").write_text("")
    (site_dir / "extra.pth").write_text("")
    entry = bin_dir / "kirocrew"
    entry.write_text("#!/bin/sh\n")
    real_entry = tmp_path / "elsewhere" / "kirocrew"
    real_entry.parent.mkdir()
    real_entry.write_text("#!/bin/sh\n")
    (local_bin / "kirocrew").symlink_to(real_entry)

    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "executable", str(bin_dir / "python"))
    monkeypatch.setattr(seals, "_gateway_site_dirs", lambda: [str(site_dir)])
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    got = seals._resolved_startup_surface_targets()

    assert str(prefix / "pyvenv.cfg") in got
    assert str(site_dir / "sitecustomize.py") in got
    assert str(site_dir / "extra.pth") in got
    assert str(entry) in got
    # The link in ~/.local/bin is sealed in both spellings.
    assert str(local_bin / "kirocrew") in got
    assert os.path.realpath(real_entry) in got
    # Files that do not exist are never listed.
    assert str(site_dir / "usercustomize.py") not in got
    assert str(bin_dir / "python") not in got


def test_startup_targets_are_empty_when_the_interpreter_facts_cannot_be_read(monkeypatch):
    def boom():
        raise OSError("no site")

    monkeypatch.setattr(seals, "_gateway_site_dirs", boom)
    assert seals._resolved_startup_surface_targets() == ()


def test_startup_targets_tolerate_a_path_the_filesystem_rejects(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(sys, "executable", "")
    monkeypatch.setattr(seals, "_gateway_site_dirs", lambda: [])
    (tmp_path / "pyvenv.cfg").write_text("")

    def reject(path):
        raise OSError("denied")

    monkeypatch.setattr(os.path, "lexists", reject)
    assert seals._resolved_startup_surface_targets() == ()


def test_startup_targets_keep_the_lexical_name_when_realpath_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "prefix", str(tmp_path))
    monkeypatch.setattr(sys, "executable", "")
    # An empty executable resolves the launcher beside the cwd; run in an empty directory
    # so a checkout's own "kirocrew" folder is not picked up (Windows CI).
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(seals, "_gateway_site_dirs", lambda: [])
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "nohome"))
    cfg = tmp_path / "pyvenv.cfg"
    cfg.write_text("")

    def reject(path):
        raise ValueError("embedded null")

    monkeypatch.setattr(os.path, "realpath", reject)
    assert seals._resolved_startup_surface_targets() == (str(cfg),)


def test_site_dir_targets_list_existing_directories_in_both_spellings(monkeypatch, tmp_path):
    real_dir = tmp_path / "real-site"
    real_dir.mkdir()
    link = tmp_path / "link-site"
    make_dir_link(link, real_dir)
    missing = tmp_path / "missing-site"
    monkeypatch.setattr(seals, "_gateway_site_dirs", lambda: [str(link), str(missing)])
    monkeypatch.setattr(seals, "_ensure_enabled_user_site", lambda: None)

    got = seals._resolved_site_package_dir_targets()

    assert got == (str(link), os.path.realpath(real_dir))


def test_site_dir_targets_are_empty_when_the_site_lookup_fails(monkeypatch):
    def boom():
        raise OSError("no site")

    monkeypatch.setattr(seals, "_gateway_site_dirs", boom)
    assert seals._resolved_site_package_dir_targets() == ()


def test_site_dir_targets_skip_a_directory_check_that_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(seals, "_gateway_site_dirs", lambda: [str(tmp_path)])
    monkeypatch.setattr(seals, "_ensure_enabled_user_site", lambda: None)

    def reject(path):
        raise OSError("denied")

    monkeypatch.setattr(os.path, "isdir", reject)
    assert seals._resolved_site_package_dir_targets() == ()


def test_site_dir_targets_keep_the_lexical_name_when_realpath_fails(monkeypatch, tmp_path):
    monkeypatch.setattr(seals, "_gateway_site_dirs", lambda: [str(tmp_path)])
    monkeypatch.setattr(seals, "_ensure_enabled_user_site", lambda: None)

    def reject(path):
        raise ValueError("embedded null")

    monkeypatch.setattr(os.path, "realpath", reject)
    assert seals._resolved_site_package_dir_targets() == (str(tmp_path),)


def _real_ensure_user_site():
    """The suite pins the function to a no-op; the real one stays on ``__wrapped__``."""
    fn = seals._ensure_enabled_user_site
    return getattr(fn, "__wrapped__", fn)


def test_enabled_user_site_is_created_owner_only(monkeypatch, tmp_path):
    user_dir = tmp_path / "user-site"
    monkeypatch.setattr(site, "ENABLE_USER_SITE", True)
    monkeypatch.setattr(site, "getusersitepackages", lambda: str(user_dir))
    _real_ensure_user_site()()
    assert user_dir.is_dir()
    if os.name == "posix":
        assert (user_dir.stat().st_mode & 0o777) == 0o700


def test_a_disabled_user_site_is_left_alone(monkeypatch, tmp_path):
    user_dir = tmp_path / "user-site"
    monkeypatch.setattr(site, "ENABLE_USER_SITE", False)
    monkeypatch.setattr(site, "getusersitepackages", lambda: str(user_dir))
    _real_ensure_user_site()()
    assert not user_dir.exists()


def test_user_site_creation_never_raises(monkeypatch):
    def boom():
        raise RuntimeError("no site")

    monkeypatch.setattr(site, "ENABLE_USER_SITE", True)
    monkeypatch.setattr(site, "getusersitepackages", boom)
    _real_ensure_user_site()()


def _point_gateway_site_at(monkeypatch, path):
    import kiro_crew.sandbox_site_prefix as prefix_mod

    monkeypatch.setattr(prefix_mod, "gateway_site_prefix", lambda: path)


def test_gateway_site_root_is_created_and_sealed(monkeypatch, tmp_path):
    root = tmp_path / "data" / "gateway-site"
    root.parent.mkdir()
    _point_gateway_site_at(monkeypatch, root)
    got = seals._resolved_gateway_site_targets()
    assert got == (str(root),)
    assert root.is_dir()


def test_gateway_site_root_through_a_link_lists_both_spellings(monkeypatch, tmp_path):
    real_dir = tmp_path / "real-gateway-site"
    real_dir.mkdir()
    link = tmp_path / "gateway-site"
    make_dir_link(link, real_dir)
    _point_gateway_site_at(monkeypatch, link)
    assert seals._resolved_gateway_site_targets() == (str(link), os.path.realpath(real_dir))


def test_gateway_site_is_empty_when_the_prefix_cannot_be_named(monkeypatch):
    import kiro_crew.sandbox_site_prefix as prefix_mod

    def boom():
        raise RuntimeError("no data home")

    monkeypatch.setattr(prefix_mod, "gateway_site_prefix", boom)
    assert seals._resolved_gateway_site_targets() == ()


def test_gateway_site_is_empty_when_the_root_cannot_be_made(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    _point_gateway_site_at(monkeypatch, blocker / "gateway-site")
    assert seals._resolved_gateway_site_targets() == ()


def test_gateway_site_is_empty_when_the_directory_check_raises(monkeypatch, tmp_path):
    _point_gateway_site_at(monkeypatch, tmp_path / "gateway-site")

    def reject(path):
        raise OSError("denied")

    monkeypatch.setattr(os.path, "isdir", reject)
    assert seals._resolved_gateway_site_targets() == ()


def test_gateway_site_keeps_the_lexical_name_when_realpath_fails(monkeypatch, tmp_path):
    root = Path(tmp_path / "gateway-site")
    root.mkdir()
    _point_gateway_site_at(monkeypatch, root)

    def reject(path):
        raise ValueError("embedded null")

    monkeypatch.setattr(os.path, "realpath", reject)
    assert seals._resolved_gateway_site_targets() == (str(root),)

"""The prebuilt dashboard a cloud launch ships in its source tarball (cloud/source_dashboard.py)."""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest
from cloud_staging_walk_helpers import (  # noqa: F401 -- the fixture registers by import
    host_directories_out_of_the_staging_walk,
)
from conftest_opt_in import make_escaping_link

from kiro_crew.cloud import source, source_dashboard
from kiro_crew.pod import provision
from kiro_crew.testing.links import make_dir_link

pytestmark = pytest.mark.usefixtures("host_directories_out_of_the_staging_walk")

_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"
_DIST = "src/kiro_crew/static/dist"
_STAMP = "kirocrew-build-source.txt"


def _checkout(root: Path, stamp: str = _TREE, base: str = "") -> Path:
    dist = root / _DIST
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text(
        f'<script type="module" src="{base}/assets/app.js"></script>\n'
    )
    (dist / "assets" / "app.js").write_text("//js\n")
    (dist / "server.pem").write_text("-----BEGIN KEY-----\n")
    (dist / _STAMP).write_text(stamp + "\n")
    (root / "app.py").write_text("x = 1\n")
    return dist


def _git_answers(monkeypatch, *, dirty: bool = False, tree: object = _TREE) -> list:
    calls: list = []

    def _oid(root, pathspec):
        calls.append(("rev-parse", pathspec))
        return tree

    def _dirty(root):
        calls.append(("status", "website"))
        return dirty

    monkeypatch.setattr(provision, "_resolve_oid", _oid)
    monkeypatch.setattr(provision, "_website_dirty", _dirty)
    return calls


class TestPrebuiltDashboard:
    def test_a_bundle_stamped_with_the_shipped_website_tree_ships(self, monkeypatch, tmp_path):
        dist = _checkout(tmp_path)
        calls = _git_answers(monkeypatch)
        assert source_dashboard.prebuilt_dashboard(tmp_path) == dist.resolve()
        assert calls == [("rev-parse", "website"), ("status", "website")]

    def test_a_stale_stamp_rebuilds_on_the_instance(self, monkeypatch, tmp_path):
        _checkout(tmp_path, stamp="0" * 40)
        _git_answers(monkeypatch)
        assert source_dashboard.prebuilt_dashboard(tmp_path) is None

    def test_a_dirty_website_rebuilds(self, monkeypatch, tmp_path):
        _checkout(tmp_path)
        _git_answers(monkeypatch, dirty=True)
        assert source_dashboard.prebuilt_dashboard(tmp_path) is None

    def test_no_head_tree_rebuilds(self, monkeypatch, tmp_path):
        _checkout(tmp_path)
        _git_answers(monkeypatch, tree=None)
        assert source_dashboard.prebuilt_dashboard(tmp_path) is None

    def test_no_stamp_asks_git_nothing(self, monkeypatch, tmp_path):
        dist = _checkout(tmp_path)
        (dist / _STAMP).unlink()
        calls = _git_answers(monkeypatch)
        assert source_dashboard.prebuilt_dashboard(tmp_path) is None
        assert calls == []

    def test_a_vite_build_id_over_a_matching_fingerprint_wins(self, monkeypatch, tmp_path):
        dist = _checkout(tmp_path)
        (dist / "build-id.json").write_text('{"buildId": "x", "websiteTree": "' + "0" * 40 + '"}\n')
        _git_answers(monkeypatch)
        assert source_dashboard.prebuilt_dashboard(tmp_path) is None

    @pytest.mark.parametrize("base", ["/proxy/kirocrew", "/team+crew", "/team%20crew", "/assets"])
    def test_a_sub_path_build_rebuilds(self, monkeypatch, tmp_path, base):
        _checkout(tmp_path, base=base)
        calls = _git_answers(monkeypatch)
        assert source_dashboard.prebuilt_dashboard(tmp_path) is None
        assert calls == []

    def test_a_bundle_without_index_rebuilds(self, monkeypatch, tmp_path):
        dist = _checkout(tmp_path)
        (dist / "index.html").unlink()
        _git_answers(monkeypatch)
        assert source_dashboard.prebuilt_dashboard(tmp_path) is None

    @pytest.mark.parametrize("home", [_DIST, f"{_DIST}/assets/runtime-home"])
    def test_a_data_home_inside_the_bundle_ships_no_bundle(self, monkeypatch, tmp_path, home):
        _checkout(tmp_path)
        (tmp_path / home / "contacts.json").parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / home / "contacts.json").write_text("{}\n")
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / home))
        _git_answers(monkeypatch)
        assert source_dashboard.prebuilt_dashboard(tmp_path) is None

    def test_a_data_home_elsewhere_keeps_the_bundle(self, monkeypatch, tmp_path):
        dist = _checkout(tmp_path)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "data-home"))
        _git_answers(monkeypatch)
        assert source_dashboard.prebuilt_dashboard(tmp_path) == dist.resolve()

    def test_a_bundle_linked_from_outside_the_checkout_rebuilds(self, monkeypatch, tmp_path):
        outside = _checkout(tmp_path / "elsewhere")
        repo = tmp_path / "repo"
        (repo / "src" / "kiro_crew" / "static").mkdir(parents=True)
        make_dir_link(repo / _DIST, outside)
        _git_answers(monkeypatch)
        assert source_dashboard.prebuilt_dashboard(repo) is None


class TestTarballCarriesTheDashboard:
    @pytest.fixture(autouse=True)
    def _plain_tree(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(source, "_tracked_attr_values", lambda root, names, attr: {})
        _floor_monkeypatch.setattr(source, "_git_tracked_files", lambda root: ["app.py"])

    def test_tar_fallback_adds_the_bundle_files_but_not_links_or_keys(self, tmp_path):
        dist = _checkout(tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.py").write_text("TOKEN = 'x'\n")
        # A file symlink on POSIX, a directory junction on Windows.
        linked = make_escaping_link(dist, outside)
        tarball = source._tar_fallback(tmp_path, dashboard=dist)
        try:
            with tarfile.open(tarball) as tf:
                names = set(tf.getnames())
        finally:
            tarball.unlink()
        assert {"app.py", f"{_DIST}/index.html", f"{_DIST}/assets/app.js"} <= names
        assert f"{_DIST}/{_STAMP}" in names
        assert f"{_DIST}/{linked}" not in names
        assert not any("secret.py" in n for n in names)
        assert f"{_DIST}/server.pem" not in names

    def test_a_linked_directory_in_the_bundle_is_not_walked(self, tmp_path):
        dist = _checkout(tmp_path)
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "secret.py").write_text("TOKEN = 'x'\n")
        make_dir_link(dist / "linked", outside)
        tarball = source._tar_fallback(tmp_path, dashboard=dist)
        try:
            with tarfile.open(tarball) as tf:
                names = tf.getnames()
        finally:
            tarball.unlink()
        assert f"{_DIST}/index.html" in names
        assert not any("secret.py" in n for n in names)

    def test_refiltered_archive_appends_the_bundle(self, tmp_path):
        dist = _checkout(tmp_path / "repo")
        raw = tmp_path / "raw.tar"
        with tarfile.open(raw, "w") as tf:
            ti = tarfile.TarInfo("app.py")
            ti.size = 6
            tf.addfile(ti, io.BytesIO(b"x = 1\n"))
        with raw.open("rb") as raw_fh:
            filtered = source._refilter_archive(raw_fh, dashboard=dist)
        try:
            with tarfile.open(filtered) as tf:
                names = tf.getnames()
        finally:
            filtered.unlink()
        assert names[0] == "app.py"
        assert f"{_DIST}/index.html" in names

    def test_build_source_tarball_hands_the_bundle_to_the_packager(self, monkeypatch, tmp_path):
        dist = _checkout(tmp_path)
        monkeypatch.setattr(source, "repo_exec_driver_reason", lambda root, **_k: "")
        monkeypatch.setattr(source, "_tracked_paths_use_a_filter", lambda root: False)
        monkeypatch.setattr(source, "_tracked_tree_is_dirty", lambda root: True)
        monkeypatch.setattr(source, "prebuilt_dashboard", lambda root: dist)
        staged = source.build_source_tarball(tmp_path)
        try:
            with tarfile.open(staged.path) as tf:
                assert f"{_DIST}/index.html" in tf.getnames()
        finally:
            staged.path.unlink()

    def test_a_tree_with_repo_named_drivers_ships_no_bundle(self, monkeypatch, tmp_path):
        _checkout(tmp_path)
        monkeypatch.setattr(source, "repo_exec_driver_reason", lambda root, **_k: "drivers")

        def _must_not_ask(root):  # pragma: no cover - must not be called
            raise AssertionError("the bundle check runs git, which such a tree must not")

        monkeypatch.setattr(source, "prebuilt_dashboard", _must_not_ask)
        staged = source.build_source_tarball(tmp_path)
        try:
            with tarfile.open(staged.path) as tf:
                assert f"{_DIST}/index.html" not in tf.getnames()
        finally:
            staged.path.unlink()

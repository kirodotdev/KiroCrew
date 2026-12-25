"""Where the gateway finds the dashboard bundle it serves (``kiro_crew.served_dist``).

A universal macOS app stages the bundle once, at ``backend-dist/dashboard-dist``,
and leaves ``static/dist`` out of both backends (``packaging/build-desktop.sh``,
``stage_dashboard_dist``). Every other install keeps ``kiro_crew/static/dist``.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from kiro_crew import platform_compat_runtime, sandbox_tiers, served_dist
from kiro_crew.served_dist import BUNDLED_DASHBOARD_DIST_ENV

SCRIPT = Path(__file__).parent.parent / "packaging" / "build-desktop.sh"


@pytest.fixture(autouse=True)
def _no_inherited_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(BUNDLED_DASHBOARD_DIST_ENV, raising=False)


def _backend_package(root: Path, *, with_static: bool) -> Path:
    """A ``kiro_crew`` package inside a universal app's arm64 backend under *root*."""
    pkg = (
        root
        / "backend-dist"
        / "kirocrew-backend-arm64"
        / "lib"
        / "python3.12"
        / "site-packages"
        / "kiro_crew"
    )
    pkg.mkdir(parents=True)
    if with_static:
        (pkg / "static" / "dist").mkdir(parents=True)
        (pkg / "static" / "dist" / "index.html").write_text("own", encoding="utf-8")
    return pkg


def _shared(root: Path) -> Path:
    shared = root / "backend-dist" / "dashboard-dist"
    (shared / "vendor").mkdir(parents=True)
    (shared / "index.html").write_text("shared", encoding="utf-8")
    (shared / "vendor" / "tailwindcss-browser.js").write_text("tw", encoding="utf-8")
    return shared


def test_a_source_checkout_or_wheel_serves_its_own_static_dist(tmp_path: Path) -> None:
    pkg = tmp_path / "src" / "kiro_crew"
    pkg.mkdir(parents=True)
    (tmp_path / "dashboard-dist").mkdir()
    (tmp_path / "dashboard-dist" / "index.html").write_text("x", encoding="utf-8")
    assert served_dist.shared_dist_dir(pkg) is None
    assert served_dist.dist_dir(pkg) == pkg / "static" / "dist"


def test_a_single_arch_backend_keeps_its_own_bundle(tmp_path: Path) -> None:
    pkg = _backend_package(tmp_path, with_static=True)
    _shared(tmp_path)
    assert served_dist.dist_dir(pkg) == pkg / "static" / "dist"


def test_a_universal_backend_serves_the_one_shared_bundle(tmp_path: Path) -> None:
    pkg = _backend_package(tmp_path, with_static=False)
    shared = _shared(tmp_path)
    assert served_dist.dist_dir(pkg) == shared


def test_the_shell_named_bundle_wins_and_a_relative_name_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg = _backend_package(tmp_path, with_static=False)
    sibling = _shared(tmp_path)
    named = tmp_path / "Resources" / "backend-dist" / "dashboard-dist"
    named.mkdir(parents=True)
    (named / "index.html").write_text("named", encoding="utf-8")
    monkeypatch.setenv(BUNDLED_DASHBOARD_DIST_ENV, str(named))
    assert served_dist.dist_dir(pkg) == named
    monkeypatch.setenv(BUNDLED_DASHBOARD_DIST_ENV, "dashboard-dist")
    assert served_dist.dist_dir(pkg) == sibling


def test_an_inherited_name_never_moves_a_checkout_or_an_index_less_bundle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shell started from the app inherits the variable; a dev gateway ignores it."""
    named = _shared(tmp_path / "app")
    monkeypatch.setenv(BUNDLED_DASHBOARD_DIST_ENV, str(named))
    checkout = tmp_path / "src" / "kiro_crew"
    checkout.mkdir(parents=True)
    assert served_dist.dist_dir(checkout) == checkout / "static" / "dist"
    pkg = _backend_package(tmp_path / "bare", with_static=False)
    monkeypatch.delenv(BUNDLED_DASHBOARD_DIST_ENV)
    assert served_dist.dist_dir(pkg) == pkg / "static" / "dist"


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink")
def test_a_dangling_dev_link_still_counts_as_the_packages_own(tmp_path: Path) -> None:
    pkg = _backend_package(tmp_path, with_static=False)
    _shared(tmp_path)
    (pkg / "static").mkdir()
    (pkg / "static" / "dist").symlink_to(tmp_path / "not-built")
    assert served_dist.dist_dir(pkg) == pkg / "static" / "dist"


def test_the_runtime_root_name_matches_platform_compat() -> None:
    assert served_dist.BACKEND_DIST_DIRNAME == platform_compat_runtime.BUNDLED_BACKEND_DIST_DIRNAME


def test_the_shared_bundle_is_sealed_like_the_package(tmp_path: Path) -> None:
    pkg = _backend_package(tmp_path, with_static=False)
    shared = _shared(tmp_path)
    targets = sandbox_tiers._shared_dashboard_dist_targets_cached.__wrapped__(str(pkg))
    assert os.path.normpath(str(shared)) in targets
    own = _backend_package(tmp_path / "single", with_static=True)
    assert sandbox_tiers._shared_dashboard_dist_targets_cached.__wrapped__(str(own)) == ()


def _function(name: str) -> str:
    match = re.search(
        rf"^{name}\(\) \{{.*?^\}}", SCRIPT.read_text(encoding="utf-8"), re.DOTALL | re.MULTILINE
    )
    assert match, f"{name}() not found in packaging/build-desktop.sh"
    return match.group(0)


def test_only_a_non_universal_backend_stages_its_own_bundle() -> None:
    body = _function("build_backend")
    guard = body.index('if [ "$UNIVERSAL" != "1" ]; then')
    assert body.index('stage_dashboard_dist "$sp/kiro_crew/static/dist"') > guard
    text = SCRIPT.read_text(encoding="utf-8")
    x64 = text.index('build_backend "$PBS_X64"')
    assert text.index('stage_dashboard_dist "$ELECTRON_DIR/backend-dist/dashboard-dist"') > x64


def _stage(root: Path, dest: Path) -> subprocess.CompletedProcess[str]:
    script = (
        f"set -euo pipefail\nROOT={shlex.quote(str(root))}\n"
        f"{_function('drop_precompressed_dist')}\n{_function('stage_dashboard_dist')}\n"
        f"stage_dashboard_dist {shlex.quote(str(dest))}"
    )
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, encoding="utf-8")


@pytest.mark.skipif(os.name == "nt", reason="stage_dashboard_dist is a POSIX bash helper")
def test_staging_copies_plain_files_and_refuses_a_link(tmp_path: Path) -> None:
    dist = tmp_path / "website" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (dist / "assets" / "a.js").write_text("x", encoding="utf-8")
    (dist / "assets" / "a.js.gz").write_bytes(b"gz")
    dest = tmp_path / "backend-dist" / "dashboard-dist"
    assert _stage(tmp_path, dest).returncode == 0
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == [
        "assets/a.js",
        "index.html",
    ]
    (dist / "assets" / "b.js").symlink_to(dist / "assets" / "a.js")
    refused = _stage(tmp_path, dest)
    assert refused.returncode != 0
    assert "link the signing service refuses" in refused.stderr

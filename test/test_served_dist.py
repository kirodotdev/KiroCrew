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

from kiro_crew import platform_compat_bundle, sandbox_tiers, served_dist

SCRIPT = Path(__file__).parent.parent / "packaging" / "build-desktop.sh"


def _backend_package(root: Path, backend: str = "kirocrew-backend-arm64") -> Path:
    """A ``kiro_crew`` package inside the app backend tree *backend* under *root*."""
    pkg = root / "backend-dist" / backend / "lib" / "python3.12" / "site-packages" / "kiro_crew"
    pkg.mkdir(parents=True)
    return pkg


def test_a_source_checkout_or_wheel_serves_its_own_static_dist(tmp_path: Path) -> None:
    for pkg in (
        tmp_path / "src" / "kiro_crew",
        tmp_path / "venv" / "lib" / "python3.12" / "site-packages" / "kiro_crew",
    ):
        assert served_dist.shared_dist_dir(pkg) is None
        assert served_dist.dist_dir(pkg) == pkg / "static" / "dist"


def test_a_single_arch_backend_keeps_its_own_bundle(tmp_path: Path) -> None:
    pkg = _backend_package(tmp_path, "kirocrew-backend")
    assert served_dist.dist_dir(pkg) == pkg / "static" / "dist"


@pytest.mark.parametrize("backend", ["kirocrew-backend-arm64", "kirocrew-backend-x64"])
def test_both_universal_backends_serve_the_one_shared_bundle(tmp_path: Path, backend: str) -> None:
    pkg = _backend_package(tmp_path, backend)
    assert served_dist.dist_dir(pkg) == tmp_path / "backend-dist" / "dashboard-dist"


def test_the_choice_reads_nothing_from_disk(tmp_path: Path) -> None:
    """It runs at gateway import, so it is lexical: no path here exists."""
    pkg = tmp_path / "absent" / "backend-dist" / "kirocrew-backend-x64" / "kiro_crew"
    assert served_dist.dist_dir(pkg) == tmp_path / "absent" / "backend-dist" / "dashboard-dist"
    assert not (tmp_path / "absent").exists()


def test_the_layout_names_match_the_build_script_and_platform_compat() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert served_dist.BACKEND_DIST_DIRNAME == platform_compat_bundle.BUNDLED_BACKEND_DIST_DIRNAME
    for backend in served_dist.UNIVERSAL_BACKEND_DIRNAMES:
        assert (
            f'build_backend "$PBS_{"ARM64" if backend.endswith("arm64") else "X64"}" "$ELECTRON_DIR/backend-dist/{backend}"'
            in text
        )
    single = served_dist.SINGLE_ARCH_BACKEND_DIRNAME
    assert f'build_backend "$PBS_DIR" "$ELECTRON_DIR/backend-dist/{single}"' in text
    assert f'"$ELECTRON_DIR/backend-dist/{served_dist.SHARED_DIST_DIRNAME}"' in text


def test_the_shared_bundle_is_sealed_with_the_package(tmp_path: Path) -> None:
    pkg = _backend_package(tmp_path)
    shared = os.path.normpath(str(tmp_path / "backend-dist" / "dashboard-dist"))
    assert sandbox_tiers.install_root_targets_for(str(pkg)) == [os.path.normpath(str(pkg)), shared]
    own = _backend_package(tmp_path / "single", "kirocrew-backend")
    assert sandbox_tiers.install_root_targets_for(str(own)) == [os.path.normpath(str(own))]


def _function(name: str, script: Path = SCRIPT) -> str:
    match = re.search(
        rf"^{name}\(\) \{{.*?^\}}", script.read_text(encoding="utf-8"), re.DOTALL | re.MULTILINE
    )
    assert match, f"{name}() not found in {script}"
    return match.group(0)


def test_only_a_non_universal_backend_stages_its_own_bundle() -> None:
    body = _function("build_backend")
    guard = body.index('if [ "$UNIVERSAL" != "1" ]; then')
    assert body.index('stage_dashboard_dist "$sp/kiro_crew/static/dist"') > guard
    # The copy pip installs from a checkout that ran `make build` would win.
    assert body.index('rm -rf "$sp/kiro_crew/static/dist"') > body.index("  else\n", guard)
    text = SCRIPT.read_text(encoding="utf-8")
    x64 = text.index('build_backend "$PBS_X64"')
    assert text.index('stage_dashboard_dist "$ELECTRON_DIR/backend-dist/dashboard-dist"') > x64


def _stage(root: Path, dest: Path) -> subprocess.CompletedProcess[str]:
    drop = _function("drop_precompressed_dist", SCRIPT.with_name("desktop-bytecode.sh"))
    script = (
        f"set -euo pipefail\nROOT={shlex.quote(str(root))} OS=darwin\n"
        f"{drop}\n{_function('stage_dashboard_dist')}\n"
        f"stage_dashboard_dist {shlex.quote(str(dest))}"
    )
    return subprocess.run(
        ["bash", "-c", script], cwd=root, capture_output=True, text=True, encoding="utf-8"
    )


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


@pytest.mark.skipif(os.name == "nt", reason="stage_dashboard_dist is a POSIX bash helper")
def test_a_linked_source_bundle_is_refused_before_anything_is_deleted(tmp_path: Path) -> None:
    built = tmp_path / "built"
    (built / "assets").mkdir(parents=True)
    (built / "index.html").write_text("<html></html>", encoding="utf-8")
    (built / "assets" / "a.js.gz").write_bytes(b"gz")
    (tmp_path / "website").mkdir()
    (tmp_path / "website" / "dist").symlink_to(built)
    refused = _stage(tmp_path, tmp_path / "backend-dist" / "dashboard-dist")
    assert refused.returncode != 0
    assert "link the signing service refuses" in refused.stderr
    assert (built / "assets" / "a.js.gz").is_file()

"""Where the gateway keeps provisioned accelerators, and why a sandboxed child cannot
write it.

``gateway-site`` is a crew-home READONLY leaf beside ``extras``. Only wheels whose sha256
is pinned are unpacked into it (``test_provisioning_wheels.py``).
"""

from __future__ import annotations

import hashlib
import io
import sys
import zipfile
from pathlib import Path

import pytest

from kiro_crew import provisioned_prefix, sandbox_leaves, sandbox_precreate


def test_the_prefix_is_its_own_sealed_leaf(tmp_path: Path) -> None:
    leaf = provisioned_prefix.GATEWAY_SITE_LEAF
    assert leaf == "gateway-site"
    assert leaf in sandbox_leaves._CREW_READONLY_LEAVES
    assert leaf in sandbox_precreate._CREW_PRECREATE_READONLY_DIR_LEAVES
    assert leaf in sandbox_precreate._CREW_NOFOLLOW_READONLY_DIR_LEAVES
    assert leaf in sandbox_precreate._DELEGATED_OVERLAP_LEAF_REASONS
    # A sandboxed Crew process may import the accelerators, so it may read them.
    assert leaf in sandbox_leaves._CREW_CHILD_READABLE_LEAVES
    tag = sys.implementation.cache_tag
    assert provisioned_prefix.gateway_site_dir(tmp_path) == tmp_path / "gateway-site" / tag


def test_the_staging_dir_is_outside_the_sealed_leaf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    staging = provisioned_prefix.provisioning_staging_dir("usearch")
    assert staging == tmp_path / "provisioning-staging" / "usearch"
    assert staging != provisioned_prefix.provisioning_staging_dir("faiss-cpu")
    assert provisioned_prefix.PROVISIONING_STAGING_LEAF not in sandbox_leaves._CREW_READONLY_LEAVES


def test_the_prefix_goes_before_site_packages_once_and_runs_no_pth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    site = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    monkeypatch.setattr(sys, "path", ["stdlib", str(site), "other"])
    prefix = provisioned_prefix.gateway_site_dir(tmp_path)
    # Absent: nothing is added.
    provisioned_prefix.add_gateway_site_to_path(tmp_path)
    assert sys.path == ["stdlib", str(site), "other"]
    prefix.mkdir(parents=True)
    # A plain insert does not process a path configuration file (site.addsitedir would).
    (prefix / "extra.pth").write_text(
        "import kiro_crew.provisioned_prefix as m; m._PTH_RAN = True\n", encoding="utf-8"
    )
    provisioned_prefix.add_gateway_site_to_path(tmp_path)
    provisioned_prefix.add_gateway_site_to_path(tmp_path)
    assert sys.path == ["stdlib", str(prefix), str(site), "other"]
    assert not getattr(provisioned_prefix, "_PTH_RAN", False)


def test_start_up_adds_a_provisioned_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.config import paths

    prefix = provisioned_prefix.gateway_site_dir(tmp_path)
    prefix.mkdir(parents=True)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    assert paths.ensure_data_home() == tmp_path
    assert str(prefix) in sys.path


# --------------------------------------------------------------------------- #
# Promoting verified wheels into the prefix.
# --------------------------------------------------------------------------- #


def _wheel(path: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("fakepkg/__init__.py", "VALUE = 7\n")
        zf.writestr("fakepkg/sub.py", "VALUE = 7\n")
        zf.writestr("fakepkg-1.0.dist-info/METADATA", "Name: fakepkg\nVersion: 1.0\n")
        zf.writestr("fakepkg-1.0.dist-info/RECORD", "")
    data = buf.getvalue()
    path.write_bytes(data)
    return data


def _promote(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, staging_name: str) -> Path:
    from kiro_crew import provisioning_wheels as pw

    staging = tmp_path / staging_name
    staging.mkdir()
    fn = "fakepkg-1.0-py3-none-any.whl"
    monkeypatch.setitem(
        pw.PINNED_WHEEL_SHA256, fn, hashlib.sha256(_wheel(staging / fn)).hexdigest()
    )
    dest = provisioned_prefix.gateway_site_dir(tmp_path)
    pw.promote_staged_wheels(staging, dest, expected_dist="fakepkg")
    return dest


@pytest.fixture
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from kiro_crew.config import paths

    monkeypatch.setattr(paths, "data_home", lambda: tmp_path)
    monkeypatch.setattr(sys, "path", list(sys.path))
    return tmp_path


def test_a_promoted_prefix_is_put_on_the_path(_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dest = _promote(_home, monkeypatch, "staging")
    assert (dest / "fakepkg" / "sub.py").is_file()
    sys.path[:] = [p for p in sys.path if p != str(dest)]
    provisioned_prefix.add_gateway_site_to_path(_home)
    assert str(dest) in sys.path


def test_two_promotes_at_once_keep_both_packages(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from kiro_crew import provisioning_wheels as pw

    dest = provisioned_prefix.gateway_site_dir(_home)
    stagings = []
    for dist in ("pkga", "pkgb"):
        staging = _home / f"staging-{dist}"
        staging.mkdir()
        fn = f"{dist}-1.0-py3-none-any.whl"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(f"{dist}/__init__.py", "VALUE = 1\n")
            zf.writestr(f"{dist}-1.0.dist-info/METADATA", f"Name: {dist}\nVersion: 1.0\n")
        (staging / fn).write_bytes(buf.getvalue())
        monkeypatch.setitem(pw.PINNED_WHEEL_SHA256, fn, hashlib.sha256(buf.getvalue()).hexdigest())
        stagings.append((staging, dist))
    errors: list[BaseException] = []

    def run(staging: Path, dist: str) -> None:
        try:
            pw.promote_staged_wheels(staging, dest, expected_dist=dist)
        except BaseException as exc:  # noqa: BLE001 -- reported below
            errors.append(exc)

    threads = [threading.Thread(target=run, args=item) for item in stagings]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert (dest / "pkga" / "__init__.py").is_file() and (dest / "pkgb" / "__init__.py").is_file()
    # The unpack work directory is never inside the prefix.
    assert not any(entry.name.startswith(".promote-") for entry in dest.iterdir())


def test_a_promote_replaces_a_linked_prefix_and_leaves_its_target_alone(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.testing.links import make_dir_link

    target = _home / "elsewhere"
    target.mkdir()
    (target / "keep.txt").write_text("x", encoding="utf-8")
    dest = provisioned_prefix.gateway_site_dir(_home)
    dest.parent.mkdir(parents=True)
    make_dir_link(dest, target)
    assert _promote(_home, monkeypatch, "staging") == dest
    assert not dest.is_symlink() and (dest / "fakepkg" / "__init__.py").is_file()
    assert sorted(p.name for p in target.iterdir()) == ["keep.txt"]

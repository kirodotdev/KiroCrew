"""Where the gateway keeps provisioned accelerators, and why a sandboxed child cannot write it.

The prefix lives under the ``extras`` leaf, so the existing seal on that leaf (the same
one the channel SDKs use) is what keeps the gateway its only writer.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from kiro_crew import provisioned_prefix, sandbox_leaves, sdk_extras
from kiro_crew.security import paths_lists


def test_the_prefix_is_under_the_sealed_extras_leaf(tmp_path: Path) -> None:
    assert provisioned_prefix.EXTRAS_LEAF == sdk_extras.EXTRAS_LEAF
    assert provisioned_prefix.EXTRAS_LEAF in sandbox_leaves._CREW_READONLY_LEAVES
    assert provisioned_prefix.EXTRAS_LEAF in paths_lists._CREW_SECRET_LEAVES
    # Not an sdk_extras extra, so its activate never reads the accelerators.
    assert provisioned_prefix.ACCELERATORS_DIR not in sdk_extras.INSTALLABLE
    tag = sys.implementation.cache_tag
    assert provisioned_prefix.gateway_site_dir(tmp_path) == (
        tmp_path / "extras" / "accelerators" / tag
    )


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

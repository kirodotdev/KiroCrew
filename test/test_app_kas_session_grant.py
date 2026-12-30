"""``permissions.kasSession``: the KAS modes and settings keys an app's own chats may ask for.

Pinned here: the manifest key's shape, that a key Kiro Crew sets itself cannot be
declared, that the family is a staged explicit-only grant an install approves and an
update that adds an entry holds, and that the reader fails closed.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew.apps import execution, kas_session_grant
from kiro_crew.apps.manager import (
    APP_MANIFEST_FILENAME,
    _read_installed,
    _write_installed,
    disable_app,
    enable_app,
    get_app,
    install_app,
    update_app,
)
from kiro_crew.apps.manifest import AppManifest, Permissions
from kiro_crew.apps.point_grants import explicit_only_grant_families, point_grant_families
from kiro_crew.apps.update_consent import widened_permissions

APP = "specboard"
DECLARED = {"modes": ["spec"], "settings": ["_specWorkflowTasks"]}
ENTRIES = ["mode:spec", "setting:_specWorkflowTasks"]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "kirocrew-home"
    home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    (home / "config.json").write_text(
        json.dumps({"agent": {"apps_allow_third_party": True}}), encoding="utf-8"
    )
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _name: None)
    yield home


def _source(tmp_path: Path, declared: object, version: str = "1.0.0") -> Path:
    source = tmp_path / f"source-{version}" / APP
    source.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Spec Board",
        "description": "runs specs",
        "permissions": {} if declared is None else {"kasSession": declared},
    }
    (source / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return source


def _install(tmp_path: Path, declared: object) -> None:
    assert install_app(_source(tmp_path, declared)).ok
    meta = _read_installed(APP)
    assert meta is not None
    meta.enabled = True
    _write_installed(APP, meta)


def _errors(declared: object) -> list[str]:
    manifest = AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"kasSession": declared}}
    )
    return [e for e in manifest.validate() if "kasSession" in e]


def test_the_family_is_registered_explicit_only() -> None:
    assert kas_session_grant.GRANT_FAMILY in point_grant_families()
    assert kas_session_grant.GRANT_FAMILY in explicit_only_grant_families()


def test_a_declaration_round_trips_and_names_its_entries() -> None:
    perms = Permissions.from_dict({"kasSession": DECLARED})
    assert perms.to_dict()["kasSession"] == DECLARED
    assert kas_session_grant.kas_session_grant_entries(perms) == {"kasSession": ENTRIES}
    assert "kasSession" not in Permissions().to_dict()
    assert _errors(DECLARED) == []


@pytest.mark.parametrize(
    "bad",
    [
        "spec",
        {"modes": "spec"},
        {"settings": [1]},
        {"modes": ["spec", "spec"]},
        {"modes": ["has space"]},
        {"settings": ["not-an-identifier"]},
        {"modes": ["spec"], "extra": True},
    ],
)
def test_a_bad_shape_is_a_manifest_error(bad: object) -> None:
    assert _errors(bad)


@pytest.mark.parametrize("owned", ["workflows", "codeIntelligence", "memory", "sandbox"])
def test_a_key_kiro_crew_sets_cannot_be_declared(owned: str) -> None:
    assert any("set by Kiro Crew itself" in e for e in _errors({"settings": [owned]}))
    assert kas_session_grant.declared_entries({"settings": [owned]}) == []


def test_the_catalog_and_the_install_summary_disclose_it() -> None:
    from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest
    from kiro_crew.apps.permissions import format_permissions_summary

    disclosed = _disclosed_permissions_manifest({"permissions": {"kasSession": DECLARED}})
    assert disclosed == {"permissions": {"kasSession": DECLARED}}
    summary = format_permissions_summary(
        AppManifest.from_dict(
            {"name": APP, "version": "1.0.0", "permissions": {"kasSession": DECLARED}}
        )
    )
    assert "mode spec" in summary and "setting _specWorkflowTasks" in summary


def test_an_added_entry_is_a_widening() -> None:
    old = {"kasSession": {"modes": ["spec"]}}
    assert widened_permissions(old, {"kasSession": DECLARED}) == ["kasSession"]
    assert widened_permissions({"kasSession": DECLARED}, old) == []


@pytest.mark.usefixtures("home")
def test_an_install_approves_it_and_an_update_that_adds_an_entry_holds_it(
    tmp_path: Path,
) -> None:
    _install(tmp_path, {"modes": ["spec"]})
    assert kas_session_grant.approved_entries(APP) == frozenset({"mode:spec"})
    assert update_app(_source(tmp_path, DECLARED, "1.1.0")).ok
    assert get_app(APP)["kasSessionGrant"] == {
        "approved": ["mode:spec"],
        "staged": ["setting:_specWorkflowTasks"],
    }
    assert kas_session_grant.undeclared(APP, ENTRIES) == ["setting:_specWorkflowTasks"]
    assert enable_app(APP, grants_consent={"kasSession": ["setting:_specWorkflowTasks"]}).ok
    assert kas_session_grant.undeclared(APP, ENTRIES) == []


@pytest.mark.usefixtures("home")
def test_a_disabled_untrusted_or_unknown_app_holds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, DECLARED)
    assert kas_session_grant.approved_entries(APP) == frozenset(ENTRIES)
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _n: "untrusted")
    assert kas_session_grant.approved_entries(APP) == frozenset()
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _n: None)
    assert disable_app(APP).ok
    assert kas_session_grant.approved_entries(APP) == frozenset()
    assert kas_session_grant.approved_entries("not-installed") == frozenset()

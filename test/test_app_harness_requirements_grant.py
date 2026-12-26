"""``permissions.harnessRequirements``: the owner's consent to a required run.

Pinned here: the manifest key's shape, that the family is a staged explicit-only grant
(an install approves nothing in it, an update that adds a name holds it), that a name
the host does not know stays on disk and grants nothing, and that the reader
``approved_requirements`` fails closed (``rfc-app-run-tool-enforcement.md`` section 3).
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew.apps import execution, harness_requirements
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

APP = "seats"
REQ = ["tools_allowlist"]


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


def _source(tmp_path: Path, reqs: object, version: str = "1.0.0") -> Path:
    source = tmp_path / f"source-{version}" / APP
    source.mkdir(parents=True)
    permissions = {} if reqs is None else {"harnessRequirements": reqs}
    manifest = {
        "name": APP,
        "version": version,
        "displayName": "Seats",
        "description": "plays a game",
        "permissions": permissions,
    }
    (source / APP_MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")
    return source


def _install(tmp_path: Path, reqs: object) -> None:
    assert install_app(_source(tmp_path, reqs)).ok
    meta = _read_installed(APP)
    assert meta is not None
    meta.enabled = True
    _write_installed(APP, meta)


def test_the_family_is_registered_explicit_only() -> None:
    assert harness_requirements.GRANT_KEY in point_grant_families()
    assert harness_requirements.GRANT_KEY in explicit_only_grant_families()


def test_the_catalog_discloses_the_known_names_before_install() -> None:
    from kiro_crew.apps.official_catalog import _disclosed_permissions_manifest

    disclosed = _disclosed_permissions_manifest(
        {"permissions": {"harnessRequirements": ["not_a_guarantee", *REQ, *REQ]}}
    )
    assert disclosed == {"permissions": {"harnessRequirements": REQ}}
    for bad in ("tools_allowlist", ["not_a_guarantee"], [1]):
        assert (
            _disclosed_permissions_manifest({"permissions": {"harnessRequirements": bad}}) is None
        )


def test_the_key_round_trips_and_an_unknown_name_is_kept() -> None:
    perms = Permissions.from_dict({"harnessRequirements": ["tools_allowlist", "later_thing"]})
    assert perms.harnessRequirements == ["tools_allowlist", "later_thing"]
    assert perms.to_dict()["harnessRequirements"] == ["tools_allowlist", "later_thing"]
    # Kept on disk, granting nothing: only a known name is a grant entry.
    assert harness_requirements.harness_requirements_grant_entries(perms) == {
        "harnessRequirements": ["tools_allowlist"]
    }
    assert "harnessRequirements" not in Permissions().to_dict()


@pytest.mark.parametrize("bad", ["tools_allowlist", [1], [""], ["a", "a"]])
def test_a_bad_shape_is_a_manifest_error(bad: object) -> None:
    manifest = AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"harnessRequirements": bad}}
    )
    assert any("harnessRequirements" in e for e in manifest.validate())


def test_an_unknown_name_is_not_a_load_error() -> None:
    manifest = AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"harnessRequirements": ["later"]}}
    )
    assert not any("harnessRequirements" in e for e in manifest.validate())


def test_the_install_summary_names_it() -> None:
    from kiro_crew.apps.permissions import format_permissions_summary

    manifest = AppManifest.from_dict(
        {"name": APP, "version": "1.0.0", "permissions": {"harnessRequirements": REQ}}
    )
    summary = format_permissions_summary(manifest)
    assert harness_requirements.INSTALL_WORDS in summary


@pytest.mark.usefixtures("home")
def test_install_stages_it_the_owner_approves_and_an_added_name_waits(tmp_path: Path) -> None:
    _install(tmp_path, REQ)
    assert harness_requirements.approved_requirements(APP) == frozenset()
    assert get_app(APP)["harnessRequirementsGrant"] == {"approved": [], "staged": REQ}
    assert enable_app(APP, grants_consent={"harnessRequirements": REQ}).ok
    assert harness_requirements.approved_requirements(APP) == frozenset(REQ)
    assert get_app(APP)["harnessRequirementsGrant"] == {"approved": REQ, "staged": []}


@pytest.mark.usefixtures("home")
def test_an_update_that_adds_it_holds_it_back(tmp_path: Path) -> None:
    _install(tmp_path, None)
    assert enable_app(APP, grants_consent={}).ok
    assert update_app(_source(tmp_path, REQ, "1.1.0")).ok
    assert harness_requirements.approved_requirements(APP) == frozenset()
    assert get_app(APP)["harnessRequirementsGrant"]["staged"] == REQ


@pytest.mark.usefixtures("home")
def test_a_dropped_name_and_a_disable_end_the_grant(tmp_path: Path) -> None:
    _install(tmp_path, REQ)
    assert enable_app(APP, grants_consent={"harnessRequirements": REQ}).ok
    assert update_app(_source(tmp_path, [], "1.1.0")).ok
    assert harness_requirements.approved_requirements(APP) == frozenset()
    assert update_app(_source(tmp_path, REQ, "1.2.0")).ok
    assert harness_requirements.approved_requirements(APP) == frozenset()


@pytest.mark.usefixtures("home")
def test_a_disabled_untrusted_or_unknown_app_holds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(tmp_path, REQ)
    assert enable_app(APP, grants_consent={"harnessRequirements": REQ}).ok
    assert harness_requirements.approved_requirements(APP) == frozenset(REQ)
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _n: "untrusted")
    assert harness_requirements.approved_requirements(APP) == frozenset()
    monkeypatch.setattr(execution, "third_party_ceiling_closed", lambda _n: None)
    assert disable_app(APP).ok
    assert harness_requirements.approved_requirements(APP) == frozenset()
    assert harness_requirements.approved_requirements("not-installed") == frozenset()
    assert harness_requirements.approved_requirements("") == frozenset()


def test_an_unreadable_grant_approves_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.apps.manager as manager

    def _boom(_name):
        raise OSError("unreadable")

    monkeypatch.setattr(manager, "is_app_enabled", _boom)
    assert harness_requirements.approved_requirements(APP) == frozenset()


@pytest.mark.usefixtures("home")
def test_the_waiting_signal_and_the_app_page_approval_agree(tmp_path: Path) -> None:
    """What the bell note, ``permissionsWaiting`` and the CLI column read as waiting is
    exactly what the app's page stages and its approval sends, and that approval ends it."""
    from kiro_crew.apps import permissions_waiting_note as waiting

    _install(tmp_path, REQ)
    row = get_app(APP)["harnessRequirementsGrant"]
    assert waiting.waiting_permissions(APP) == {"harnessRequirements": REQ}
    assert waiting.has_permissions_waiting(APP) is True
    # The page sends back the staged entries it shows (``AppDetailPage`` approve).
    assert enable_app(APP, grants_consent={"harnessRequirements": row["staged"]}).ok
    assert waiting.waiting_permissions(APP) == {}
    assert waiting.has_permissions_waiting(APP) is False
    assert get_app(APP)["harnessRequirementsGrant"] == {"approved": REQ, "staged": []}


@pytest.mark.usefixtures("home")
def test_an_update_that_adds_it_waits_on_the_page_that_stages_it(tmp_path: Path) -> None:
    from kiro_crew.apps import permissions_waiting_note as waiting

    _install(tmp_path, None)
    assert enable_app(APP, grants_consent={}).ok
    assert waiting.waiting_permissions(APP) == {}
    assert update_app(_source(tmp_path, REQ, "1.1.0")).ok
    assert waiting.waiting_permissions(APP) == {
        "harnessRequirements": get_app(APP)["harnessRequirementsGrant"]["staged"]
    }
    assert waiting.waiting_permissions(APP) == {"harnessRequirements": REQ}

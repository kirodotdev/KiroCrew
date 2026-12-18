"""A ``hostData`` entry only the owner approves, on a built-in and at its adoption.

``host_data_grants.OWNER_ONLY_ENTRIES`` names the entries whose data the gateway cannot
redact: the chat pictures, ``export.sessions.attachments``, go byte for byte. Two readers
use the one tuple, each at call time:

- a built-in's start (``manager.builtin_approved_grants``) keeps such an entry only where
  the owner's stored approval holds it and the copy still declares it, as it keeps an
  unattended grant, and approves the copy's other ``hostData`` entries by shipping;
- an adoption carries such an entry held (``builtin_adoption_checks.held_outside_carried``,
  which the adoption check ``widening_refusal`` and the swap ``manager_install.update_app``
  both call), and any other held ``hostData`` entry still refuses it on both paths.

Pinned here: the tuple and its one reader on the swap; a tree that declares the pictures
past the copy adopts, on the check and the real swap, with the entry held and its call
refused ``not_approved``; every other entry past the copy, alone or beside the pictures,
is refused by both; a start, a first record and a frozen copy approve the pictures only
with the owner's stored approval; the owner's approval on the app's page approves them,
a restart keeps it and a copy that stops declaring them drops it; moving the tuple moves
the check, the swap and the start together; and an unattended grant is held as before.
The swap cases run the real ``adopt_builtin_record`` on the adoption tests' fixture
built-in, offline: the git fetch clones a local bare repository.

Owning spec: docs/system-specs/modules/app-kit-platform.md, § 55 and § 33.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import git_repo_templates
import pytest
from builtin_adoption_helpers import (
    NAME,
    REPOSITORY,
    VERSION,
    build_world,
    requires_git,
    shipped_manifest,
    write_builtin_record,
)

from kiro_crew.apps import builtin_adoption_checks as checks
from kiro_crew.apps import host_data_grants as grants
from kiro_crew.apps import host_exec_grants, manager, unattended_grant
from kiro_crew.apps.builtin_adoption_baseline import (
    GrantBaseline,
    deleted_copy_baseline,
    freeze_grant_inputs,
)
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.config.loader import _invalidate_config_cache
from kiro_crew.config.resolution import reset_degraded_observations

ROOT = Path(__file__).resolve().parents[1]
KEY = grants.GRANT_KEY
SESSIONS = grants.EXPORT_SESSIONS
PICTURES = grants.EXPORT_SESSIONS_ATTACHMENTS
ARTIFACTS = grants.ARTIFACTS_READ
#: What the app's page sends when the owner approves the held pictures entry.
CONSENT = {KEY: [PICTURES]}
WIDENING = "permission_widening"
#: Every entry that is not the owner's alone, each refused past the copy.
_SHIPPED_BY_COPY = [e for e in grants.DECLARABLE if e not in grants.OWNER_ONLY_ENTRIES]

repo_templates = git_repo_templates.repo_templates  # the fixture, bound for this module


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch, sel_private_root):
    """Every test writes into its own data home and SEL root."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text("{}", encoding="utf-8")
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))
    reset_degraded_observations()
    yield
    reset_degraded_observations()


def _permissions(*entries: str, **more: Any) -> dict[str, Any]:
    """The fixture built-in's own permissions, declaring *entries* of ``hostData``."""
    permissions: dict[str, Any] = {**shipped_manifest()["permissions"], **more}
    if entries:
        permissions[KEY] = list(entries)
    return permissions


def _copy_of(*entries: str, **more: Any) -> dict[str, Any]:
    """The fixture built-in's ``app.json`` declaring *entries* of ``hostData``."""
    return shipped_manifest(permissions=_permissions(*entries, **more))


def _manifest(*entries: str) -> AppManifest:
    return AppManifest.from_dict(
        {"name": NAME, "version": VERSION, "permissions": _permissions(*entries)}
    )


def _frozen(*entries: str, stored: dict[str, Any] | None = None) -> GrantBaseline:
    """What a frozen copy declaring *entries* gives the check: the record a start writes."""
    return deleted_copy_baseline(freeze_grant_inputs(_copy_of(*entries)), stored)


def _held(baseline: GrantBaseline, manifest: AppManifest) -> dict[str, list[str]]:
    """What the held-back check of both the check and the swap holds, before either carries."""
    declared = grant_source(manifest)
    approved = manager._approved_grants_after_manifest_change(
        existing_approved=baseline.approved,
        old_permissions=baseline.grants,
        new_permissions=declared,
    )
    held = manager._held_back_entries(approved, declared)
    return {family: entries for family, entries in held.items() if entries}


def _stored() -> list[str]:
    return (manager._read_approved_grants(NAME) or {}).get(KEY, [])


# -- the tuple -----------------------------------------------------------------------


def test_the_owner_only_entries_are_one_tuple_beside_the_table() -> None:
    assert grants.OWNER_ONLY_ENTRIES == (PICTURES,)
    assert set(grants.OWNER_ONLY_ENTRIES) <= set(grants.DECLARABLE)
    # The swap reads the check's own answer and keeps no list of its own.
    swap = (ROOT / "src" / "kiro_crew" / "apps" / "manager_install.py").read_text(encoding="utf-8")
    assert "held_outside_carried" in swap
    assert "ADOPTION_CARRIED_FAMILIES" not in swap


def test_only_the_owner_only_entries_leave_the_host_data_family() -> None:
    held = {KEY: [ARTIFACTS, SESSIONS, PICTURES], "api": ["/api/browse-dirs"]}
    for family in checks.ADOPTION_CARRIED_FAMILIES:
        held[family] = ["x"]
    outside = checks.held_outside_carried(held)
    assert outside == {KEY: [ARTIFACTS, SESSIONS], "api": ["/api/browse-dirs"]}
    assert held[KEY] == [ARTIFACTS, SESSIONS, PICTURES], "the caller's set is not changed"


# -- the adoption check --------------------------------------------------------------


def test_the_check_passes_the_pictures_past_the_copy_and_holds_them() -> None:
    baseline, manifest = _frozen(SESSIONS), _manifest(SESSIONS, PICTURES)
    assert _held(baseline, manifest) == {KEY: [PICTURES]}
    assert checks.widening_refusal(manifest, baseline) is None


@pytest.mark.parametrize("entry", _SHIPPED_BY_COPY)
def test_the_check_refuses_any_other_entry_past_the_copy(entry: str) -> None:
    baseline, manifest = _frozen(), _manifest(entry)
    assert _held(baseline, manifest) == {KEY: [entry]}
    assert checks.widening_refusal(manifest, baseline) == WIDENING


def test_the_check_refuses_another_entry_held_beside_the_pictures() -> None:
    """Carrying the pictures never lets another held entry through with them."""
    baseline, manifest = _frozen(SESSIONS), _manifest(ARTIFACTS, SESSIONS, PICTURES)
    assert _held(baseline, manifest) == {KEY: [ARTIFACTS, PICTURES]}
    assert checks.widening_refusal(manifest, baseline) == WIDENING


# -- the real swap -------------------------------------------------------------------


@pytest.fixture
def adoption(tmp_path, monkeypatch, repo_templates):
    """A factory: the fixture built-in, its copy declaring *copy* of ``hostData`` and its
    pinned tree *tree*.

    The record and its stored set are what a start with that copy writes
    (``builtin_approved_grants``), and the owner's enable marker stands. Returns the world
    the real swap adopts from and the tree's manifest.
    """

    def make(*, copy: tuple[str, ...], tree: tuple[str, ...]) -> tuple[Any, AppManifest]:
        wheel = _copy_of(*copy)
        world = build_world(
            tmp_path,
            monkeypatch,
            templates=repo_templates,
            wheel_manifest=wheel,
            permissions=_permissions(*tree),
        )
        monkeypatch.setattr(manager, "discover_builtin_apps", lambda: [])
        write_builtin_record(manifest=wheel)
        manager._write_approved_grants(NAME, manager.builtin_approved_grants(grant_source(wheel)))
        assert host_exec_grants.grant_host_exec(NAME)
        _invalidate_config_cache()
        pinned = json.loads((world.tree / "app.json").read_text(encoding="utf-8"))
        return world, AppManifest.from_dict(pinned)

    yield make
    manager.invalidate_orphan_cache()


def _swap(world: Any) -> Any:
    return manager.adopt_builtin_record(
        NAME, world.tree, repository=REPOSITORY, commit=world.commit
    )


def _refused_by_both(world: Any, manifest: AppManifest) -> None:
    """The check and the real swap both refuse, and the record stays the built-in's."""
    assert checks.permission_refusal(NAME, manifest) == WIDENING
    refused = _swap(world)
    assert (refused.ok, refused.error_code) == (False, "adoption_would_widen")
    assert manager.builtin_owns_installed(NAME)


@requires_git
def test_the_real_swap_adopts_the_pictures_held_and_their_call_waits_for_the_owner(adoption):
    world, manifest = adoption(copy=(SESSIONS,), tree=(SESSIONS, PICTURES))
    assert checks.permission_refusal(NAME, manifest) is None

    result = _swap(world)
    assert result.ok, (result.error_code, result.error)
    record = manager._read_installed(NAME)
    assert record is not None
    assert (record.origin, record.sourceCommit, record.enabled) == ("registry", world.commit, True)
    # Carried, not approved: the swap stores only what the copy's approval covers.
    assert _stored() == [SESSIONS]
    assert grants.grant_refusal(NAME, PICTURES) == grants.NOT_APPROVED
    assert grants.grant_refusal(NAME, SESSIONS) == ""
    assert grants.host_data_grant_row(NAME, manager.get_app_manifest(NAME)) == {
        "hostDataGrant": {"approved": [SESSIONS], "staged": [PICTURES]}
    }


@requires_git
@pytest.mark.parametrize("entry", _SHIPPED_BY_COPY)
def test_the_real_swap_refuses_any_other_entry_past_the_copy(adoption, entry: str):
    world, manifest = adoption(copy=(), tree=(entry,))
    _refused_by_both(world, manifest)


@requires_git
def test_the_real_swap_refuses_another_entry_held_beside_the_pictures(adoption):
    world, manifest = adoption(copy=(SESSIONS,), tree=(ARTIFACTS, SESSIONS, PICTURES))
    _refused_by_both(world, manifest)


# -- a built-in's start --------------------------------------------------------------


def test_a_built_in_never_approves_the_pictures_without_the_owner() -> None:
    source = grant_source(_copy_of(ARTIFACTS, SESSIONS, PICTURES))
    ships = manager._declared_grant_entries(source)
    assert ships[KEY] == [ARTIFACTS, SESSIONS, PICTURES]
    held = {**ships, KEY: [ARTIFACTS, SESSIONS]}
    # A caller that passes no set, a first record, approves none of it.
    assert manager.builtin_approved_grants(source) == held
    for unreadable in (
        None,
        {},
        {KEY: None},
        {KEY: PICTURES},
        {KEY: [7]},
        {KEY: [ARTIFACTS]},
        {"api": [PICTURES]},
    ):
        assert manager.builtin_approved_grants(source, unreadable) == held, unreadable
    assert manager.builtin_approved_grants(source, CONSENT) == ships
    assert manager.builtin_approved_grants(source, {KEY: [PICTURES, "other"]}) == ships
    # A stored approval the copy does not declare is dropped.
    undeclared = grant_source(_copy_of(ARTIFACTS, SESSIONS))
    assert manager.builtin_approved_grants(undeclared, CONSENT)[KEY] == [ARTIFACTS, SESSIONS]


def test_a_frozen_copy_holds_the_pictures_as_a_start_does() -> None:
    frozen = _frozen(SESSIONS, PICTURES)
    assert frozen.grants is not None and frozen.grants[KEY] == [SESSIONS, PICTURES]
    assert frozen.approved is not None and frozen.approved[KEY] == [SESSIONS]
    approved = _frozen(SESSIONS, PICTURES, stored=CONSENT).approved
    assert approved is not None and approved[KEY] == [SESSIONS, PICTURES]


@pytest.fixture
def start(monkeypatch):
    """One gateway start that registers *data* as the app's built-in record."""
    monkeypatch.setattr(manager, "_BUILTIN_APPS", [])
    monkeypatch.setattr(manager, "_edition_builtin_apps", lambda: [])

    def run(data: dict[str, Any]) -> None:
        monkeypatch.setattr(manager, "discover_builtin_apps", lambda *a, **k: [data])
        manager.register_builtin_apps()

    return run


@requires_git
def test_the_owners_approval_on_the_app_page_approves_the_pictures(
    tmp_path, monkeypatch, repo_templates, start
):
    copy = _copy_of(SESSIONS, PICTURES)
    # The fixture built-in ships this copy, so the owner's enable admits it as one.
    build_world(tmp_path, monkeypatch, templates=repo_templates, wheel_manifest=copy)
    _invalidate_config_cache()

    start(copy)
    assert _stored() == [SESSIONS]
    assert grants.grant_refusal(NAME, PICTURES) == grants.NOT_APPROVED

    approved = manager.enable_app(NAME, grants_consent=CONSENT)
    assert approved.ok, approved.error
    assert _stored() == [SESSIONS, PICTURES]
    assert grants.grant_refusal(NAME, PICTURES) == ""

    start(copy)
    assert _stored() == [SESSIONS, PICTURES]
    assert grants.grant_refusal(NAME, PICTURES) == ""

    # The approval leaves the set with the entry.
    start(_copy_of(SESSIONS))
    assert _stored() == [SESSIONS]
    assert grants.grant_refusal(NAME, PICTURES) == grants.NOT_DECLARED

    # A copy that declares it again finds no approval to carry: it waits for the owner.
    start(copy)
    assert _stored() == [SESSIONS]
    assert grants.grant_refusal(NAME, PICTURES) == grants.NOT_APPROVED


# -- one tuple for every reader ------------------------------------------------------


@pytest.fixture
def artifacts_owner_only(monkeypatch):
    """The tuple moved: ``artifacts.read`` is the owner's alone, the pictures are not."""
    monkeypatch.setattr(grants, "OWNER_ONLY_ENTRIES", (ARTIFACTS,))


def test_the_moved_tuple_moves_the_check_and_the_start(artifacts_owner_only) -> None:
    assert checks.widening_refusal(_manifest(ARTIFACTS), _frozen()) is None
    assert checks.widening_refusal(_manifest(SESSIONS, PICTURES), _frozen(SESSIONS)) == WIDENING
    source = grant_source(_copy_of(ARTIFACTS, SESSIONS, PICTURES))
    assert manager.builtin_approved_grants(source)[KEY] == [SESSIONS, PICTURES]
    assert manager.builtin_approved_grants(source, {KEY: [ARTIFACTS]})[KEY] == [
        ARTIFACTS,
        SESSIONS,
        PICTURES,
    ]


@requires_git
def test_the_moved_tuple_lets_the_swap_carry_its_entry(adoption, artifacts_owner_only):
    world, manifest = adoption(copy=(), tree=(ARTIFACTS,))
    assert checks.permission_refusal(NAME, manifest) is None
    result = _swap(world)
    assert result.ok, (result.error_code, result.error)
    assert _stored() == []
    assert grants.grant_refusal(NAME, ARTIFACTS) == grants.NOT_APPROVED


@requires_git
def test_the_moved_tuple_makes_the_swap_refuse_the_pictures(adoption, artifacts_owner_only):
    world, manifest = adoption(copy=(SESSIONS,), tree=(SESSIONS, PICTURES))
    _refused_by_both(world, manifest)


# -- the unattended rule -------------------------------------------------------------


def test_the_unattended_rule_is_unchanged_beside_the_pictures() -> None:
    family, entry = unattended_grant.GRANT_FAMILY, unattended_grant.GRANT_ENTRY
    source = grant_source(_copy_of(SESSIONS, PICTURES, **{family: True}))
    ships = manager._declared_grant_entries(source)
    assert ships[family] == [entry]
    held = {**ships, family: [], KEY: [SESSIONS]}
    assert manager.builtin_approved_grants(source) == held
    for unreadable in (None, {}, {family: None}, {family: entry}, {family: [7]}, {"api": [entry]}):
        assert manager.builtin_approved_grants(source, unreadable) == held, unreadable
    # Each family keeps only the owner's own approval of it.
    assert manager.builtin_approved_grants(source, {family: [entry]}) == {**held, family: [entry]}
    assert manager.builtin_approved_grants(source, CONSENT) == {**held, KEY: [SESSIONS, PICTURES]}
    assert manager.builtin_approved_grants(source, {family: [entry, "other"]})[family] == [entry]
    undeclared = grant_source(_copy_of(SESSIONS, PICTURES))
    assert manager.builtin_approved_grants(undeclared, {family: [entry]})[family] == []

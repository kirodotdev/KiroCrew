"""A built-in's wheel copy never approves ``permissions.unattended`` for the owner.

A built-in approves what its copy ships at every start (``register_builtin_apps``), with
one exception: an unattended grant lets the app's own agents run tasks no one watches, so
``manager_builtins.builtin_approved_grants`` keeps that family only where the record's
stored set, the owner's own approval, holds it. Pinned here on a wheel copy that declares
the permissions Auto-Improvement's last one did, read from its pin row's frozen copy:

- a first start holds it (``not_approved``) with the owner's enable standing, and stores
  every other family exactly as the copy ships it, ``members`` included;
- the owner's approval on the app's page (``enable_app``'s ``grants_consent``) approves it,
  and a restart keeps it;
- a copy that stops declaring it drops the approval, and one that declares it again waits
  for the owner;
- an entry planted in the app's own tree before the one-time import approves nothing,
  and the import leaves an approval the protected store already holds;
- E9 passes a tree that declares it where the copy does, and the adoption swap's set
  carries it held when no approval is stored, from the record or from a deleted copy's
  baseline, which keeps only a stored approval the frozen copy still declares;
- the real swap (``adopt_builtin_record``, on the adoption tests' fixture built-in) of a
  tree that declares it succeeds with it held, and keeps the owner's approval, while the
  wheel copy ships and from a deleted copy's baseline; that baseline reads an unreadable
  stored set as none, and the boot path reads it once for E9 and the swap;
- a call that passes no stored set, or an unreadable one, approves none of it;
- and the frozen copy declares it, so a host that never adopted starts with it held.

Owning spec: docs/system-specs/modules/app-kit-platform.md, "Unattended tasks (level 44)".
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import git_repo_templates
import pytest
from builtin_adoption_helpers import NAME as FIXTURE
from builtin_adoption_helpers import (
    REPOSITORY,
    build_world,
    drop_wheel_copy,
    requires_git,
    shipped_manifest,
    write_builtin_record,
)

from kiro_crew import member_records
from kiro_crew.apps import builtin_adoption as adoption_mod
from kiro_crew.apps import builtin_adoption_apply as apply_mod
from kiro_crew.apps import builtin_adoption_checks as checks
from kiro_crew.apps import builtin_adoption_pins as pins_mod
from kiro_crew.apps import (
    execution,
    flag_grant,
    host_exec_grants,
    manager,
    protected_app_state,
    unattended_grant,
)
from kiro_crew.apps.builtin_adoption_baseline import (
    deleted_copy_baseline,
    freeze_grant_inputs,
    no_copy_baseline,
)
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.apps.point_grants import grant_source
from kiro_crew.config.loader import _invalidate_config_cache
from kiro_crew.config.resolution import reset_degraded_observations

NAME = "auto-improvement"
FAMILY = unattended_grant.GRANT_FAMILY
ENTRY = unattended_grant.GRANT_ENTRY
UNATTENDED = unattended_grant.UNATTENDED
#: What the app's page sends when the owner approves the held unattended grant.
CONSENT = {FAMILY: [ENTRY]}
#: The adoption fixture built-in's permissions, on its wheel copy and its pinned tree alike.
FIXTURE_PERMISSIONS = {**shipped_manifest()["permissions"], FAMILY: True}

#: The staging pass's clock.
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)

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


@pytest.fixture
def start(monkeypatch, tmp_path):
    """One gateway start that ships *data* as a wheel copy and registers its record."""
    monkeypatch.setattr(manager, "_BUILTIN_APPS", [])
    monkeypatch.setattr(manager, "_edition_builtin_apps", lambda: [])
    shipped = (tmp_path / "shipped").resolve()
    copy = shipped / "auto_improvement"
    copy.mkdir(parents=True)
    monkeypatch.setattr(execution, "_BUILTINS_DIR", shipped)

    def run(data: dict[str, Any]) -> None:
        (copy / "app.json").write_text(json.dumps(data), encoding="utf-8")
        execution.invalidate_shipped_builtin_apps()
        monkeypatch.setattr(manager, "discover_builtin_apps", lambda *a, **k: [data])
        manager.register_builtin_apps()

    yield run
    execution.invalidate_shipped_builtin_apps()


def _frozen_permissions() -> dict[str, Any]:
    """What the app's last wheel copy declared, as its pin row froze it."""
    table = Path(pins_mod.__file__).with_name("adoption-pins.json")
    rows = json.loads(table.read_text(encoding="utf-8"))["pins"]
    (frozen,) = [row[pins_mod.DELETED_COPY_KEY] for row in rows if row["name"] == NAME]
    return frozen["permissions"]


def _copy(*, declare: bool) -> dict[str, Any]:
    """A wheel copy with those permissions, declaring ``permissions.unattended`` or not."""
    data: dict[str, Any] = {
        "name": NAME,
        "version": "1.0.16",
        "displayName": "Auto-Improvement",
        "description": "A stand-in for the deleted wheel copy.",
        "author": "kirocrew",
        "permissions": _frozen_permissions(),
    }
    if declare:
        data["permissions"][FAMILY] = True
    else:
        data["permissions"].pop(FAMILY, None)
    return data


def _ships(data: dict[str, Any]) -> dict[str, list[str]]:
    """Everything *data* declares, which a start approves for every other family."""
    return manager._declared_grant_entries(grant_source(data))


def _row() -> dict[str, Any]:
    return unattended_grant.unattended_grant_row(NAME, manager.get_app_manifest(NAME))


def test_a_first_start_holds_it_and_approves_everything_else_the_copy_ships(start):
    data = _copy(declare=True)
    start(data)
    # The owner's enable mints the sealed marker, so approval is all that is missing.
    enabled = manager.enable_app(NAME)
    assert enabled.ok, enabled.error

    ships = _ships(data)
    assert ships[FAMILY] == [ENTRY]
    assert ships["members"], "the copy's members grant is one the start approves"
    assert manager._read_approved_grants(NAME) == {**ships, FAMILY: []}
    assert UNATTENDED.refusal(NAME) == flag_grant.NOT_APPROVED
    assert _row() == {"unattendedGrant": {"approved": False, "staged": True}}


def test_the_owners_approval_survives_a_restart_until_the_copy_drops_the_flag(start):
    data = _copy(declare=True)
    start(data)
    approved = manager.enable_app(NAME, grants_consent=CONSENT)
    assert approved.ok, approved.error
    assert UNATTENDED.refusal(NAME) == ""
    assert _row() == {"unattendedGrant": {"approved": True, "staged": False}}

    start(data)
    assert manager._read_approved_grants(NAME)[FAMILY] == [ENTRY]
    assert UNATTENDED.refusal(NAME) == ""

    # No route takes one flag grant back; the approval leaves the set with the flag.
    start(_copy(declare=False))
    assert manager._read_approved_grants(NAME)[FAMILY] == []
    assert UNATTENDED.refusal(NAME) == flag_grant.NOT_DECLARED

    # A copy that declares it again finds no approval to carry: it waits for the owner.
    start(data)
    assert manager._read_approved_grants(NAME)[FAMILY] == []
    assert UNATTENDED.refusal(NAME) == flag_grant.NOT_APPROVED


def _unimported(planted: dict[str, list[str]], *, keep_set: bool = False) -> None:
    """The one-time import not yet run: no marker, and *planted* in the app's own tree
    (``manager_records._import_app_tree_grants``). The protected set is removed, as on a
    host whose builds stored none, unless *keep_set*."""
    if not keep_set:
        protected_app_state.grants_path(NAME).unlink()
    records = member_records.records_dir(protected_app_state.APP_GRANTS_KIND)
    (records / protected_app_state.GRANTS_IMPORT_MARKER).unlink()
    legacy = manager.app_dir(NAME) / manager.APPROVED_GRANTS_FILENAME
    legacy.write_text(json.dumps(planted), encoding="utf-8")


def test_a_file_planted_in_the_apps_tree_before_the_import_approves_nothing(start):
    """No build wrote the family to an app's tree, so the import carries none from there,
    and the start has no approval to carry."""
    data = _copy(declare=True)
    start(data)
    assert manager.enable_app(NAME).ok
    _unimported({**_ships(data), FAMILY: [ENTRY]})

    start(data)
    assert protected_app_state.grants_imported()
    assert manager._read_approved_grants(NAME) == {**_ships(data), FAMILY: []}
    assert UNATTENDED.refusal(NAME) == flag_grant.NOT_APPROVED
    assert _row() == {"unattendedGrant": {"approved": False, "staged": True}}


def test_the_import_leaves_an_owner_approval_the_store_holds(start):
    """The import skips an app whose protected set exists, so a file in its tree cannot
    take the owner's approval back."""
    data = _copy(declare=True)
    start(data)
    assert manager.enable_app(NAME, grants_consent=CONSENT).ok
    _unimported({**_ships(data), FAMILY: []}, keep_set=True)

    start(data)
    assert protected_app_state.grants_imported()
    assert manager._read_approved_grants(NAME)[FAMILY] == [ENTRY]
    assert UNATTENDED.refusal(NAME) == ""


def test_adoption_passes_e9_and_the_swap_carries_it_held(start):
    data = _copy(declare=True)
    start(data)
    assert manager.enable_app(NAME).ok
    tree = AppManifest.from_dict(data)
    assert checks.permission_refusal(NAME, tree) is None

    # ``update_app``'s computation for an adoption while the wheel copy ships.
    carried = manager._approved_grants_after_manifest_change(
        existing_approved=manager._effective_approved_grants(NAME, None),
        old_permissions=grant_source(manager.get_app_manifest(NAME)),
        new_permissions=grant_source(tree),
    )
    assert ENTRY not in carried[FAMILY]
    assert carried == {**_ships(data), FAMILY: []}


def test_a_deleted_copys_baseline_holds_it_through_e9_and_the_swap():
    """With no stored set (the default), the frozen copy's baseline approves none of it."""
    data = _copy(declare=True)
    baseline = deleted_copy_baseline(freeze_grant_inputs(data))
    assert baseline.grants is not None and baseline.grants[FAMILY] == [ENTRY]
    assert baseline.approved == {**_ships(data), FAMILY: []}

    tree = AppManifest.from_dict(data)
    assert checks.widening_refusal(tree, baseline) is None
    # ``update_app``'s computation for an adoption once the wheel copy is gone.
    carried = manager._approved_grants_after_manifest_change(
        existing_approved=baseline.approved,
        old_permissions=baseline.grants,
        new_permissions=grant_source(tree),
    )
    assert ENTRY not in carried[FAMILY]


def test_a_deleted_copys_baseline_keeps_only_a_stored_approval_it_still_declares():
    data = _copy(declare=True)
    baseline = deleted_copy_baseline(freeze_grant_inputs(data), CONSENT)
    assert baseline.approved == {**_ships(data), FAMILY: [ENTRY]}
    tree = AppManifest.from_dict(data)
    assert checks.widening_refusal(tree, baseline) is None
    carried = manager._approved_grants_after_manifest_change(
        existing_approved=baseline.approved,
        old_permissions=baseline.grants,
        new_permissions=grant_source(tree),
    )
    assert carried[FAMILY] == [ENTRY]

    # No approval stored, or a malformed one, approves none of it.
    held = {**_ships(data), FAMILY: []}
    for stored in ({}, {FAMILY: []}, {FAMILY: None}, {FAMILY: ENTRY}, {FAMILY: [7]}):
        assert deleted_copy_baseline(freeze_grant_inputs(data), stored).approved == held, stored
    # A stored entry the frozen copy does not declare is dropped.
    undeclared = deleted_copy_baseline(freeze_grant_inputs(_copy(declare=False)), CONSENT)
    assert undeclared.approved is not None and undeclared.approved[FAMILY] == []


@pytest.fixture
def adoption(tmp_path, monkeypatch, repo_templates):
    """A factory: the fixture built-in, whose copy and pinned tree both declare the flag.

    Its record and stored set are what a start with that copy writes
    (``builtin_approved_grants``), holding the owner's approval when *approved*, and the
    owner's enable marker stands. Returns the world the real swap adopts from.
    """

    def make(*, approved: bool):
        copy = shipped_manifest(permissions=FIXTURE_PERMISSIONS)
        world = build_world(
            tmp_path,
            monkeypatch,
            templates=repo_templates,
            wheel_manifest=copy,
            permissions=FIXTURE_PERMISSIONS,
        )
        monkeypatch.setattr(manager, "discover_builtin_apps", lambda: [])
        write_builtin_record(manifest=copy)
        stored = CONSENT if approved else None
        manager._write_approved_grants(
            FIXTURE, manager.builtin_approved_grants(grant_source(copy), stored)
        )
        assert host_exec_grants.grant_host_exec(FIXTURE)
        _invalidate_config_cache()
        return world

    yield make
    manager.invalidate_orphan_cache()


def _adopted(world, baseline=None) -> None:
    """The real swap, then what it must leave: a registry record, enabled, at the pin."""
    result = manager.adopt_builtin_record(
        FIXTURE, world.tree, repository=REPOSITORY, commit=world.commit, baseline=baseline
    )
    assert result.ok, (result.error_code, result.error)
    record = manager._read_installed(FIXTURE)
    assert record is not None
    assert (record.origin, record.sourceCommit, record.enabled) == ("registry", world.commit, True)


def _fixture_row() -> dict[str, Any]:
    return unattended_grant.unattended_grant_row(FIXTURE, manager.get_app_manifest(FIXTURE))


@requires_git
def test_the_real_swap_adopts_a_tree_that_declares_it_and_keeps_it_held(adoption):
    """``update_app``'s own held check skips the family as E9 does, so the swap succeeds."""
    _adopted(adoption(approved=False))
    assert manager._read_approved_grants(FIXTURE)[FAMILY] == []
    assert UNATTENDED.refusal(FIXTURE) == flag_grant.NOT_APPROVED
    assert _fixture_row() == {"unattendedGrant": {"approved": False, "staged": True}}


@requires_git
def test_the_real_swap_keeps_the_owners_approval_while_the_copy_ships(adoption):
    _adopted(adoption(approved=True))
    assert manager._read_approved_grants(FIXTURE)[FAMILY] == [ENTRY]
    assert UNATTENDED.refusal(FIXTURE) == ""


def _no_copy_baseline(world) -> Any:
    """``no_copy_baseline`` of the fixture's pin once its wheel copy is deleted and frozen."""
    drop_wheel_copy(world)
    pin = pins_mod.adoption_pin(FIXTURE)
    assert pin is not None
    baseline = no_copy_baseline(pin)
    assert baseline is not None
    return baseline


@requires_git
def test_the_real_swap_from_a_deleted_copys_baseline_keeps_the_owners_approval(adoption):
    """The baseline reads the record's stored set, so an approved host is not asked again."""
    world = adoption(approved=True)
    baseline = _no_copy_baseline(world)
    assert baseline.approved[FAMILY] == [ENTRY]
    _adopted(world, baseline)
    assert manager._read_approved_grants(FIXTURE)[FAMILY] == [ENTRY]
    assert UNATTENDED.refusal(FIXTURE) == ""


@requires_git
def test_the_real_swap_from_a_deleted_copys_baseline_holds_an_unapproved_grant(adoption):
    world = adoption(approved=False)
    baseline = _no_copy_baseline(world)
    assert baseline.approved[FAMILY] == []
    _adopted(world, baseline)
    assert manager._read_approved_grants(FIXTURE)[FAMILY] == []
    assert UNATTENDED.refusal(FIXTURE) == flag_grant.NOT_APPROVED
    assert _fixture_row() == {"unattendedGrant": {"approved": False, "staged": True}}


@requires_git
def test_a_deleted_copys_baseline_reads_an_unreadable_stored_set_as_none(adoption):
    world = adoption(approved=True)
    protected_app_state.write_grants_text(FIXTURE, "{not json")
    assert _no_copy_baseline(world).approved[FAMILY] == []


@requires_git
@pytest.mark.asyncio
async def test_the_boot_path_hands_e9_and_the_swap_one_baseline(adoption, monkeypatch):
    """APPLY reads the deleted copy's baseline once, and E9 and the swap get that object."""
    world = adoption(approved=True)
    drop_wheel_copy(world)
    assert await adoption_mod.run_staging_pass(now=lambda: T0) == {FIXTURE: "staged"}
    read: list[Any] = []
    compared: list[Any] = []
    swapped: list[Any] = []
    real_baseline, real_refusal = apply_mod.no_copy_baseline, apply_mod.permission_refusal
    real_adopt = manager.adopt_builtin_record

    def baseline(pin):
        read.append(real_baseline(pin))
        return read[-1]

    def refusal(name, manifest, given=None):
        compared.append(given)
        return real_refusal(name, manifest, given)

    def adopt(name, tree, **kwargs):
        swapped.append(kwargs["baseline"])
        return real_adopt(name, tree, **kwargs)

    monkeypatch.setattr(apply_mod, "no_copy_baseline", baseline)
    monkeypatch.setattr(apply_mod, "permission_refusal", refusal)
    monkeypatch.setattr(manager, "adopt_builtin_record", adopt)
    assert (await adoption_mod.apply_builtin_adoptions())[FIXTURE] == "applied"
    assert len(read) == 1 and read[0] is not None
    assert [id(b) for b in compared] == [id(b) for b in swapped] == [id(read[0])]
    assert manager._read_approved_grants(FIXTURE)[FAMILY] == [ENTRY]


def test_only_a_stored_approval_the_copy_still_declares_is_carried():
    grants = grant_source(_copy(declare=True))
    held = {**_ships(_copy(declare=True)), FAMILY: []}
    # A caller that passes no set approves none of it.
    assert manager.builtin_approved_grants(grants) == held
    for unreadable in (None, {}, {FAMILY: None}, {FAMILY: ENTRY}, {FAMILY: [7]}, {"api": [ENTRY]}):
        assert manager.builtin_approved_grants(grants, unreadable) == held, unreadable
    assert manager.builtin_approved_grants(grants, CONSENT)[FAMILY] == [ENTRY]
    assert manager.builtin_approved_grants(grants, {FAMILY: [ENTRY, "other"]})[FAMILY] == [ENTRY]
    undeclared = grant_source(_copy(declare=False))
    assert manager.builtin_approved_grants(undeclared, CONSENT)[FAMILY] == []


def test_the_frozen_copy_declares_it_and_its_baseline_holds_it():
    assert _frozen_permissions().get(FAMILY) is True
    pin = pins_mod.adoption_pin(NAME)
    assert pin is not None
    baseline = no_copy_baseline(pin)
    assert baseline is not None and baseline.approved is not None
    assert baseline.grants is not None and baseline.grants[FAMILY] == [ENTRY]
    assert baseline.approved[FAMILY] == []

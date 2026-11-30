"""A deleted wheel copy's worker slot mode, carried by its pin row (app-kit-platform.md § 33 row 5).

A built-in's ``seams`` module may register the mode its page creates throwaway worker
slots under. The release that deletes the copy freezes that mode into the row's
``deletedCopy`` (``builtin_adoption_baseline.copy_worker_slot_modes``), the loader holds
it to the row's own name, and once the copy is gone the seam registry registers it from
the row, so the chat create paths keep accepting it on a host adopted at a pin whose
page still sends it.
"""

from __future__ import annotations

import json
import shutil

import pytest
import wheel_copy_limit_sources as limits
from builtin_adoption_helpers import (
    NAME,
    PACKAGE,
    install_pins,
    pin_row,
    shipped_manifest,
    write_tree,
)

from kiro_crew.apps import builtin_adoption_baseline as baseline
from kiro_crew.apps import builtin_adoption_pins as pins_mod
from kiro_crew.apps import hidden_sessions, seams

KEY = pins_mod.WORKER_SLOT_MODES_KEY
COMMIT = "a" * 40
TREE = "b" * 64
ARCHIVE = "c" * 64
SEAMS_MODULE = f"{seams.BUILTIN_SEAMS_MODULE}.py"
REGISTERS_ITS_OWN = (
    "from kiro_crew.apps import seams\n\n"
    f'APP_ID = "{NAME}"\n\n'
    "seams.register_worker_slot_mode(APP_ID)\n"
)


@pytest.fixture(autouse=True)
def _fresh_table():
    # The cached loader itself, held here: a test may patch the module's name with a
    # plain function, and that patch can still be in place when this teardown runs.
    load = pins_mod.load_adoption_pins
    load.cache_clear()
    yield
    load.cache_clear()


@pytest.fixture()
def slot_modes(monkeypatch):
    """The real worker slot modes with the shipped builtins loaded, restored after the test."""
    seams.worker_slot_modes()
    monkeypatch.setattr(seams, "_worker_slot_modes", dict(seams._worker_slot_modes))
    return seams._worker_slot_modes


def _copy(tmp_path, module: str | None):
    """A wheel copy of the fixture app, with *module* as its seams module."""
    copy = write_tree(tmp_path / "builtins" / PACKAGE, shipped_manifest())
    if module is not None:
        (copy / SEAMS_MODULE).write_text(module, encoding="utf-8")
    return copy


def _frozen(modes):
    return {"permissions": {}, "grants": {}, KEY: modes}


def _row(**overrides):
    return pin_row(COMMIT, TREE, ARCHIVE, **overrides)


# --------------------------------------------------------------------------- #
# The freeze and the loader
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "module",
    [
        REGISTERS_ITS_OWN,
        f'from kiro_crew.apps import seams\n\nseams.register_worker_slot_mode("{NAME}")\n',
        f'APP_ID: str = "{NAME}"\nregister_worker_slot_mode(APP_ID)\n'
        "register_worker_slot_mode(APP_ID)\n",
    ],
    ids=["bound-name", "literal", "annotated-twice"],
)
def test_a_copy_that_registers_its_own_mode_freezes_it(tmp_path, module):
    frozen = baseline.freeze_deleted_copy(_copy(tmp_path, module))
    assert frozen[KEY] == [NAME]
    assert pins_mod.deleted_copy_error(frozen) == ""
    assert pins_mod.parse_adoption_pins(
        {"schemaVersion": 1, "pins": [_row(deletedCopy=frozen)]}
    ).keys() == {NAME}


@pytest.mark.parametrize(
    "module",
    [None, "from kiro_crew.apps import seams\n\nseams.register(seams.SEAM_X, 'a', object())\n"],
    ids=["no-seams-module", "provider-only"],
)
def test_a_copy_that_registers_no_mode_freezes_none(tmp_path, module):
    assert KEY not in baseline.freeze_deleted_copy(_copy(tmp_path, module))


@pytest.mark.parametrize(
    "module",
    [
        "seams.register_worker_slot_mode(UNBOUND)\n",
        "seams.register_worker_slot_mode(f'{NAME}')\n",
        "seams.register_worker_slot_mode()\n",
        'seams.register_worker_slot_mode("other-app")\n',
    ],
    ids=["unbound-name", "computed", "no-argument", "another-apps-name"],
)
def test_a_mode_a_row_could_not_carry_refuses_the_freeze(tmp_path, module):
    """A copy whose mode a pin row could not carry is never frozen without it."""
    with pytest.raises(ValueError):
        baseline.freeze_deleted_copy(_copy(tmp_path, module))


@pytest.mark.parametrize("modes", [[], NAME, ["other-app"], [NAME, "other-app"], [NAME, NAME], [1]])
def test_a_row_carries_its_own_mode_and_nothing_else(modes):
    assert (
        pins_mod.parse_adoption_pins(
            {"schemaVersion": 1, "pins": [_row(deletedCopy=_frozen(modes))]}
        )
        == {}
    )


# --------------------------------------------------------------------------- #
# The reader: the seam registry, with the copy gone
# --------------------------------------------------------------------------- #


def test_a_deleted_copys_frozen_mode_is_registered_and_kept_on_resume(
    tmp_path, monkeypatch, slot_modes
):
    builtins = tmp_path / "builtins"
    builtins.mkdir()
    install_pins(monkeypatch, tmp_path / "pins.json", [_row(deletedCopy=_frozen([NAME]))])
    assert NAME not in seams.worker_slot_modes()
    seams._register_frozen_worker_slot_modes(builtins)
    assert seams.worker_slot_modes()[-1] == NAME
    # The resume and the session lists read the same registry as the create paths.
    assert hidden_sessions.resume_keeps_mode(NAME)
    assert hidden_sessions.listed_surface(NAME) == NAME


def test_a_frozen_mode_beside_a_shipped_copy_is_never_read(tmp_path, monkeypatch, slot_modes):
    copy = _copy(tmp_path, REGISTERS_ITS_OWN)
    install_pins(monkeypatch, tmp_path / "pins.json", [_row(deletedCopy=_frozen([NAME]))])
    seams._register_frozen_worker_slot_modes(copy.parent)
    assert NAME not in seams.worker_slot_modes()


def test_a_row_without_a_frozen_mode_registers_none(tmp_path, monkeypatch, slot_modes):
    frozen = _frozen([NAME])
    del frozen[KEY]
    install_pins(monkeypatch, tmp_path / "pins.json", [_row(deletedCopy=frozen)])
    before = seams.worker_slot_modes()
    seams._register_frozen_worker_slot_modes(tmp_path)
    assert seams.worker_slot_modes() == before


def test_an_unreadable_table_registers_none_and_never_raises(tmp_path, monkeypatch, slot_modes):
    def _broken():
        raise OSError("table unreadable")

    monkeypatch.setattr(pins_mod, "load_adoption_pins", _broken)
    before = seams.worker_slot_modes()
    seams._register_frozen_worker_slot_modes(tmp_path)
    assert seams.worker_slot_modes() == before


# --------------------------------------------------------------------------- #
# The limit list: the seam a row can carry, and only that one
# --------------------------------------------------------------------------- #


def test_a_deleted_copy_keeps_its_worker_mode_seam_only_through_its_row(tmp_path, monkeypatch):
    copy = _copy(tmp_path, REGISTERS_ITS_OWN)
    table = tmp_path / "adoption-pins.json"
    monkeypatch.setattr(limits, "_BUILTINS", copy.parent)
    monkeypatch.setattr(limits, "_PINS", table)

    def supplies_seams(row):
        table.write_text(json.dumps({"schemaVersion": 1, "pins": [row]}), encoding="utf-8")
        return NAME in limits.limit_sources()[limits.SEAMS]

    assert supplies_seams(_row())
    frozen = baseline.freeze_deleted_copy(copy)
    shutil.rmtree(copy)
    assert not supplies_seams(_row())
    assert supplies_seams(_row(deletedCopy=frozen))


def test_no_shipped_seams_module_registers_a_worker_mode_beside_a_provider():
    """A row carries the mode alone, so such a copy's row would stand for half of row 5.

    Its provider is code and goes with the copy. Split the module, or give the provider a
    non-wheel source, before a copy like that is deleted.
    """
    assert limits.mixed_seam_apps() == frozenset()


def test_the_seam_scan_tells_a_worker_mode_from_a_provider(tmp_path):
    path = tmp_path / SEAMS_MODULE
    path.write_text(
        "seams.register_worker_slot_mode(APP)\nseams.register(seams.SEAM_CREW_RUNTIME, APP, P)\n",
        encoding="utf-8",
    )
    assert limits._registrations(path) == (True, True)
    path.write_text("seams.register_worker_slot_mode(APP)\n", encoding="utf-8")
    assert limits._registrations(path) == (True, False)
    path.write_text("seams.register(seams.SEAM_STOPPED_LOOP_TOMBSTONE, APP, P)\n", encoding="utf-8")
    assert limits._registrations(path) == (False, False)

"""The rootdir floor imports every module that binds an owner gate before any test patches it.

``conftest_floor_facades.owner_gate_binding_module_names`` names each ``src/kiro_crew``
module whose body binds an owner gate by name, and the session floor imports them all. So
no such module is first imported while a test has replaced the gate on its source, and none
keeps a stand-in after that test's patch is undone. That preimport is best effort, so the
per-test floor ``_restore_owner_gate_bindings`` puts the real gate back on any binder that
copied a stand-in anyway (#60396).
"""

from __future__ import annotations

import sys

import pytest
from conftest_floor_facades import (
    OWNER_GATE_DEFINERS,
    OWNER_GATE_NAMES,
    _restore_owner_gate_bindings,
    owner_gate_binding_module_names,
)

from kiro_crew.dashboard.handlers import _shared_access, agent_capabilities, source_providers

_REAL = {
    "require_owner_dashboard_request": _shared_access.require_owner_dashboard_request,
    "require_owner_for_dashboard_caller": _shared_access.require_owner_for_dashboard_caller,
    "is_owner_dashboard_request": source_providers.is_owner_dashboard_request,
    "is_host_owner_dashboard_request": source_providers.is_host_owner_dashboard_request,
}


def test_the_discovery_finds_a_handler_a_card_press_imports_lazily():
    binders = owner_gate_binding_module_names()

    assert "kiro_crew.dashboard.handlers.agent_capabilities" in binders
    assert "kiro_crew.dashboard.handlers._shared_access" not in binders
    assert set(_REAL) == OWNER_GATE_NAMES


def test_every_binder_is_loaded_and_holds_the_real_gate():
    unloaded = [name for name in owner_gate_binding_module_names() if name not in sys.modules]
    stand_ins = [
        f"{name}.{gate}"
        for name in owner_gate_binding_module_names()
        if name in sys.modules
        for gate, real in _REAL.items()
        if vars(sys.modules[name]).get(gate, real) is not real
    ]

    assert unloaded == []
    assert stand_ins == []


def test_each_gate_is_named_with_the_module_that_defines_it():
    assert set(OWNER_GATE_DEFINERS) == OWNER_GATE_NAMES
    for gate, definer in OWNER_GATE_DEFINERS.items():
        assert getattr(sys.modules[definer], gate) is _REAL[gate]


def test_the_per_test_floor_puts_back_a_gate_a_late_import_copied():
    """A binder first imported under a patched gate holds the stand-in; the floor undoes it.

    The copy is simulated by writing the stand-in onto the binder directly, which is what a
    fresh ``from ._shared import require_owner_dashboard_request`` does under the patch.
    """
    real = _REAL["require_owner_dashboard_request"]
    assert agent_capabilities.require_owner_dashboard_request is real

    async def stand_in(request):
        return None

    agent_capabilities.require_owner_dashboard_request = stand_in
    try:
        cycle = _restore_owner_gate_bindings()
        next(cycle)
        assert agent_capabilities.require_owner_dashboard_request is stand_in
        with pytest.raises(StopIteration):
            next(cycle)
        assert agent_capabilities.require_owner_dashboard_request is real
    finally:
        agent_capabilities.require_owner_dashboard_request = real

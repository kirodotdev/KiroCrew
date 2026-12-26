"""The rootdir floor imports every module that binds an owner gate before any test patches it.

``conftest_floor_facades.owner_gate_binding_module_names`` names each ``src/kiro_crew``
module whose body binds an owner gate by name, and the session floor imports them all. So
no such module is first imported while a test has replaced the gate on its source, and none
keeps a stand-in after that test's patch is undone.
"""

from __future__ import annotations

import sys

from conftest_floor_facades import OWNER_GATE_NAMES, owner_gate_binding_module_names

from kiro_crew.dashboard.handlers import _shared_access, source_providers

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

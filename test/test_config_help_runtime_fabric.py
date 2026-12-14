"""Settings that behave differently with the runtime_fabric preview say so in their help.

A key only the fabric reads names the preview in its own help. A key main also has
keeps main's help in the settings schema, and the fabric's help for it lives in the
section's ``config/<section>_fabric.py`` ``HELP`` table, which names the preview.
"""

from __future__ import annotations

import pytest

from kiro_crew.config.schema import SCHEMA_REGISTRY

#: key -> the reader whose behaviour ``edition_locks.runtime_fabric_on()`` changes.
FABRIC_GATED_KEYS: dict[str, str] = {
    "agent.chat_runtime_sharing_isolate_people": "acp/chat_runtime_sharing.py share_principal_of",
    "agent.chat_runtime_sharing_max_sessions": "acp/chat_runtime_sharing.py (sharing_enabled)",
    "agent.chat_runtime_sharing_harnesses": "acp/chat_runtime_sharing.py (sharing_enabled)",
    "agent.learned_throttle_cap": "learned_throttle_cap.py enabled_now",
    "agent.workflow_default_width": "workflows/runner.py run_width",
    "dashboard.idle_slot_sweep_days": "dashboard/slot_retention.py (worker tabs not counted)",
    "dashboard.session_create_rate": "dashboard/create_rate_limit.py session_create_budget",
    "memory.consolidate_dispatched_workers": "dashboard/quiet_workers.py",
    "resource_limits.background_cpu_weight": "sandbox_slice.py background CPUWeight",
    "work_ledger.auto_resume": "dashboard/worker_recovery.py auto_resume_on",
    "work_ledger.auto_resume_tries": "dashboard/worker_recovery.py (via auto_resume_on)",
}

_HELP = {entry.path: entry.help or "" for entry in SCHEMA_REGISTRY}

_FABRIC_HELP_MODULES = (
    "integration_sections_fabric",
    "sections_agent_fabric",
    "sections_dashboard_fabric",
    "sections_limits_fabric",
    "sections_session_fabric",
    "service_sections_fabric",
)


def _fabric_help() -> dict[str, str]:
    import importlib

    table: dict[str, str] = {}
    for name in _FABRIC_HELP_MODULES:
        table.update(importlib.import_module(f"kiro_crew.config.{name}").HELP)
    return table


@pytest.mark.parametrize("key", sorted(FABRIC_GATED_KEYS))
def test_fabric_gated_help_names_the_preview(key: str) -> None:
    assert key in _HELP, f"{key} is not a settings key any more"
    help_text = _fabric_help().get(key, _HELP[key])
    assert "runtime_fabric" in help_text or "Runtime Fabric" in help_text, (
        f"{key} behaves differently with the runtime_fabric preview on "
        f"({FABRIC_GATED_KEYS[key]}), but its help does not say so"
    )


def test_a_key_main_has_shows_mains_help_and_the_fabric_table_names_the_preview():
    table = _fabric_help()
    assert table, "no fabric help"
    for key, text in table.items():
        assert key in _HELP, key
        assert "runtime_fabric" not in _HELP[key] and "Runtime Fabric" not in _HELP[key], key
        assert text != _HELP[key], key

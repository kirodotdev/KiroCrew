"""Settings that behave differently with the runtime_fabric preview say so in their help.

Settings help is one static string per key, shown the same with the preview on or
off, so a key whose behaviour the preview changes must name the preview in its
help, or a person without it reads a promise the code does not keep.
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


@pytest.mark.parametrize("key", sorted(FABRIC_GATED_KEYS))
def test_fabric_gated_help_names_the_preview(key: str) -> None:
    assert key in _HELP, f"{key} is not a settings key any more"
    assert "runtime_fabric" in _HELP[key], (
        f"{key} behaves differently with the runtime_fabric preview on "
        f"({FABRIC_GATED_KEYS[key]}), but its help does not say so"
    )

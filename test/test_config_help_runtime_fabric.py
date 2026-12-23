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
    "agent.chat_runtime_sharing_max_sessions": "acp/chat_runtime_sharing.py (sharing_enabled)",
    "agent.chat_runtime_sharing_harnesses": "acp/chat_runtime_sharing.py (sharing_enabled)",
    "agent.workflow_default_width": "workflows/runner.py run_width",
    "dashboard.idle_slot_sweep_days": "dashboard/slot_retention.py (worker tabs not counted)",
    "dashboard.session_create_rate": "dashboard/create_rate_limit.py session_create_budget",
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


def test_the_previews_help_names_each_preview_that_is_on_when_absent():
    from kiro_crew.config.sections_dashboard import FEATURE_PREVIEW_DEFAULT_ON

    text = _fabric_help()["dashboard.feature_previews"]
    assert FEATURE_PREVIEW_DEFAULT_ON and all(name in text for name in FEATURE_PREVIEW_DEFAULT_ON)


def _names_read(source: str) -> set[str]:
    """Attribute names *source* reads: ``x.<name>`` or ``getattr(x, "<name>", ...)``.
    Comments, docstrings and other strings do not count."""
    import ast

    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "getattr"
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            names.add(node.args[1].value)
    return names


def _names_read_outside_config() -> set[str]:
    from pathlib import Path

    import kiro_crew

    root = Path(kiro_crew.__file__).parent
    names: set[str] = set()
    for p in sorted(root.rglob("*.py")):
        if "config" not in p.relative_to(root).parts[:1]:
            names |= _names_read(p.read_text(encoding="utf-8"))
    return names


def test_every_key_only_the_fabric_adds_has_a_reader_outside_config():
    """A key the fabric adds that nothing reads is a setting that does nothing."""
    from kiro_crew.config.resolution import _FABRIC_FIELDS

    read = _names_read_outside_config()
    unread = [f"{section}.{key}" for section, key in _FABRIC_FIELDS if key not in read]
    assert unread == [], f"fabric keys with no reader outside config/: {unread}"


@pytest.mark.parametrize(
    ("source", "is_read"),
    [
        ("# memory.planted_key is read here\nx = 1\n", False),
        ('def f():\n    """Reads ``memory.planted_key``."""\n', False),
        ('KEY = "planted_key"\n', False),
        ("def f(cfg):\n    return cfg.memory.planted_key\n", True),
        ('def f(cfg):\n    return getattr(cfg.memory, "planted_key", None)\n', True),
    ],
    ids=["comment", "docstring", "bare-string", "attribute", "getattr"],
)
def test_only_a_real_read_counts_as_a_reader(source: str, is_read: bool) -> None:
    assert ("planted_key" in _names_read(source)) is is_read


def test_the_fabric_admission_gate_help_names_mains_critical_line():
    """The fabric's help for ``agent.admission_gate`` is main's with clauses added, so it
    names the same critical line main's does: the GB floor scaled by the percentage."""
    line = "the critical line (resource_critical_gb, scaled by resource_critical_pct)"
    assert line in _HELP["agent.admission_gate"], "main's help no longer names the line"
    assert line in _fabric_help()["agent.admission_gate"]

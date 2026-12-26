"""A planted app whose scheduled jobs run on its own agents, for the cron tests.

It has the shape Ops Mission Control's manifest has: two agents, the dispatch one
allowed to spawn only itself, four jobs each naming one of them, and the app's own
API tool. The app's repository pins its real manifest to the same shape; core ships
no copy of it, so the core tests plant this one.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

NAME = "ops-mission-control"
HEARTBEAT = "ops-mission-control-heartbeat"
DISPATCH = "ops-mission-control-dispatch"
TOOL = "ops_mission_control_api"

AGENTS: dict[str, dict[str, Any]] = {
    "agents/heartbeat.json": {
        "name": HEARTBEAT,
        "description": "Scheduled upkeep through the app's own API only.",
        "tools": ["fs_read", f"@kirocrew-core/{TOOL}"],
        "mcpServers": {},
    },
    "agents/dispatch.json": {
        "name": DISPATCH,
        "description": "Claims firing signals and investigates each one.",
        "tools": ["fs_read", f"@kirocrew-core/{TOOL}", "@kirocrew-core/spawn_run"],
        "toolsSettings": {"subagent": {"availableAgents": [DISPATCH]}},
        "mcpServers": {},
    },
}

CRONS: list[dict[str, Any]] = [
    {"name": "dispatch", "agent": DISPATCH, "every": 120, "enabled": False},
    {"name": "reconcile", "agent": HEARTBEAT, "every": 900, "enabled": False},
    {"name": "rotation-check", "agent": HEARTBEAT, "every": 300},
    {"name": "ledger-hygiene", "agent": HEARTBEAT, "cron_expr": "17 3 * * *"},
]


def plant(root: Path) -> Path:
    """Write the app's ``app.json`` and agent specs under *root*; return *root*."""
    (root / "agents").mkdir(parents=True, exist_ok=True)
    for rel, spec in AGENTS.items():
        (root / rel).write_text(json.dumps(spec), encoding="utf-8")
    crons = [
        {
            **cron,
            "message": f"Follow the {cron['name']} SOP.",
            "silent": True,
            "persistent_session": False,
        }
        for cron in CRONS
    ]
    manifest = {
        "name": NAME,
        "version": "0.0.1",
        "displayName": "Planted Ops",
        "description": "An app whose jobs run on its own agents.",
        "permissions": {"api": [f"/api/apps/{NAME}", f"/api/apps/{NAME}/*"], "cron": True},
        "agents": sorted(AGENTS),
        "crons": crons,
    }
    (root / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def manifest(root: Path) -> Any:
    """The planted app's parsed manifest, planted under *root* first."""
    from kiro_crew.apps.manifest import AppManifest

    return AppManifest.from_json_file(plant(root) / "app.json")


def cron_defs(root: Path) -> list[dict[str, Any]]:
    """The cron definitions the manifest bridge builds from the planted manifest."""
    from kiro_crew.apps.bridges_crons import _cron_defs_from_manifest

    defs, _ = _cron_defs_from_manifest(NAME, manifest(root))
    return defs


def admit(monkeypatch: Any, root: Path) -> list[dict[str, Any]]:
    """Make the manifest bridge admit the planted app's jobs, as it admits an
    installed app's, and return them."""
    import kiro_crew.apps.bridges_crons as bridges_crons

    defs = cron_defs(root)
    monkeypatch.setattr(
        bridges_crons,
        "_admitted_app_cron_defs",
        lambda name: (defs if name == NAME else [], root),
    )
    return defs

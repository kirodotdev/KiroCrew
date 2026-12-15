"""The apply route counts every conflicting or failed item.

``apply_import`` reports one ``conflicts`` entry per item that collided and one
``skipped`` entry per item that failed to write, and the entries of one
category's items are identical dicts (source, category, reason, resolvable).
``_merge_import_results`` keeps each result's own repeats and drops only the
copies of the plan's and the scan's diagnostics that a second phase repeats,
so the summary agrees with ``item_outcomes``.

The route test drives the real route and the real engine against a temporary
Codex home and a temporary Kiro Crew data home. It counts entries, never time.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import onboarding_import

pytestmark = pytest.mark.usefixtures("isolate_mcp_host_paths")

_SKILLS = ("alpha", "beta", "gamma")


def _write_codex_skills(home: Path, text: str) -> None:
    for name in _SKILLS:
        folder = home / ".codex" / "skills" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(f"# {name}\n\n{text}\n", encoding="utf-8")


def _bound_backend(home: Path, data_home: Path) -> SimpleNamespace:
    def preview_import(source_ids=None):
        return onboarding_import.preview_import(source_ids=source_ids, home=home, env={})

    def apply_import(plan, **kwargs):
        return onboarding_import.apply_import(plan, data_home=data_home, **kwargs)

    return SimpleNamespace(preview_import=preview_import, apply_import=apply_import)


def _app(module) -> web.Application:
    @web.middleware
    async def as_owner(request: web.Request, handler):
        request["user"] = "owner"
        request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[as_owner])
    app["state"] = SimpleNamespace(owner_id="owner")
    app.router.add_post("/api/onboarding/import/apply", module.api_onboarding_import_apply)
    return app


@pytest.mark.asyncio
async def test_three_conflicting_skills_are_reported_as_three(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = importlib.import_module("kiro_crew.dashboard.handlers.onboarding_import")
    home = tmp_path / "home"
    data_home = tmp_path / "crew"
    _write_codex_skills(home, "first version")
    events: list[dict[str, str]] = []
    monkeypatch.setattr(module, "_backend", lambda: _bound_backend(home, data_home))
    monkeypatch.setattr(
        module, "_sel", lambda: SimpleNamespace(log_api_access=lambda **event: events.append(event))
    )
    body = {"sources": [{"id": "codex", "categories": ["skills"]}]}

    async with TestClient(TestServer(_app(module))) as client:
        first = await client.post("/api/onboarding/import/apply", json=body)
        assert first.status == 200
        assert (await first.json())["summary"]["imported"] == 3

        # The person edits all three skills in Codex, then imports again: each
        # installed copy now differs, so each of the three is a conflict.
        _write_codex_skills(home, "second version")
        events.clear()
        second = await client.post("/api/onboarding/import/apply", json=body)
        assert second.status == 200
        summary = (await second.json())["summary"]

    rejected = [
        event
        for event in events
        if event["operation"] == "onboarding.import.item" and event["outcome"] == "rejected"
    ]
    assert len(rejected) == 3
    assert summary["imported"] == 0
    assert summary["conflicts"] == 3
    assert summary["resolvable_conflicts"] == 3
    assert summary["skipped"] == 3


def test_merge_keeps_repeated_entries_of_one_result_and_drops_cross_phase_repeats() -> None:
    module = importlib.import_module("kiro_crew.dashboard.handlers.onboarding_import")
    failed = {"source_id": "codex", "category_id": "memories", "reason": "write_failed"}
    scan_row = {"source_id": "codex", "category_id": "", "reason": "unknown_source"}
    conflict = {
        "source_id": "codex",
        "category_id": "mcp_servers",
        "reason": "destination_conflict",
        "resolvable": True,
    }
    config_phase = {"skipped": [scan_row, dict(failed), dict(failed)], "conflicts": []}
    mcp_phase = {"skipped": [dict(scan_row)], "conflicts": [dict(conflict), dict(conflict)]}

    merged = module._merge_import_results([config_phase, mcp_phase])

    # Two memories failed to write: two rows. The scan row both phases repeat: one.
    assert merged["skipped"].count(failed) == 2
    assert merged["skipped"].count(scan_row) == 1
    assert len(merged["conflicts"]) == 2

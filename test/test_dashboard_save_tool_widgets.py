"""``dashboard_save`` and a package's ``widgets``: not taken, and stored ones are kept.

Split from ``test_dashboard_save_tool.py`` to keep that file under the line cap. The
helpers and the ``store`` fixture are that file's. A package can still hold
``widgets`` (``artifact_update`` can write them), so a save must carry them.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_dashboard_save_tool import _client, _flip, _package_body, _save, _Store, store

from kiro_crew import mcp_panel
from kiro_crew.artifact_store.dashboard_package import parse_package

__all__ = ["store"]  # the fixture, imported so pytest finds it here

SKILL_DIR = Path(__file__).resolve().parents[1] / "src/kiro_crew/builtin_skills/dashboard"


def _give_stored_package_widgets(store: _Store) -> str:
    """Write a widget into the caller's stored package, as ``artifact_update`` could."""
    from kiro_crew.artifact_store.dashboard_package import canonical_package_content

    [rec] = store.records.values()
    package = parse_package(rec.content)
    package["widgets"] = [
        {
            "id": "prs",
            "title": "PRs",
            "sizes": ["small"],
            "blocks": [{"type": "metric", "label": "Open PRs", "field": "open_prs"}],
        }
    ]
    rec.content = canonical_package_content(json.dumps(package))
    return rec.slug


@pytest.mark.asyncio
async def test_a_save_keeps_the_widgets_the_stored_package_holds(monkeypatch, store):
    """A save that leaves ``widgets`` out must not erase stored ones."""
    second = _package_body()
    _flip(second)
    async with _client(monkeypatch) as client:
        assert (await _save(client, _package_body())).status == 200
        slug = _give_stored_package_widgets(store)
        resp = await _save(client, second)
        assert resp.status == 200, await resp.text()

    stored = parse_package(store.records[slug].content)
    assert stored["view"]["html"] == second["view"]["html"]
    assert [w["id"] for w in stored["widgets"]] == ["prs"]


@pytest.mark.asyncio
async def test_a_save_that_would_break_stored_widgets_is_refused(monkeypatch, store):
    """A new model without a field a stored widget binds is refused, not half-stored."""
    second = _package_body()
    del second["model"]["types"]["open_prs"]
    second["view"]["html"] = '<p data-dashboard-field="headline"></p>'
    async with _client(monkeypatch) as client:
        assert (await _save(client, _package_body())).status == 200
        slug = _give_stored_package_widgets(store)
        before = store.records[slug].content
        resp = await _save(client, second)
        body = await resp.json()

    assert resp.status == 400 and body["code"] == "invalid_package"
    assert "widgets your stored package holds" in body["error"]
    assert "'open_prs'" in body["error"]
    assert store.records[slug].content == before


def test_the_served_dashboard_skill_never_mentions_widgets():
    """The skill is copied to disk whole, so no file in it may teach widgets."""
    for path in SKILL_DIR.rglob("*"):
        if path.is_file() and path.suffix in {".md", ".json", ".html"}:
            text = path.read_text("utf-8").lower()
            assert "widget" not in text, path
            assert "home-screen" not in text and "kiro mobile" not in text, path


def test_the_save_tool_does_not_offer_widgets():
    (tool,) = [t for t in mcp_panel._list_tools() if t["name"] == "dashboard_save"]
    flat = json.dumps(tool).lower()
    assert "widget" not in flat and "home-screen" not in flat


def test_the_tool_refuses_widgets_without_calling_the_gateway(monkeypatch):
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(mcp_panel, "_strict_session_key", lambda: ("sk", ""))
    monkeypatch.setattr(
        mcp_panel,
        "_post",
        lambda _path, payload, **_kw: sent.append(payload) or {"saved": {"package": "p"}},
    )
    body = _package_body()
    body["widgets"] = []
    out = mcp_panel._call_tool("dashboard_save", body)
    assert "unknown field" in out and "widgets" in out
    assert sent == []


@pytest.mark.asyncio
async def test_the_route_refuses_widgets_and_stores_nothing(monkeypatch, store: _Store):
    body = _package_body()
    body["widgets"] = []
    async with _client(monkeypatch) as client:
        resp = await _save(client, body)
        payload = await resp.json()

    assert resp.status == 400 and payload["code"] == "validation_error"
    assert "widgets" in payload["error"]
    assert store.records == {}

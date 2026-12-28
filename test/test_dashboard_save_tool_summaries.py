"""``dashboard_save`` and ``summaries``: checked against the refresh types in force.

The helpers and the ``store`` fixture are ``test_dashboard_save_tool.py``'s.
"""

from __future__ import annotations

import pytest
from test_dashboard_save_tool import _client, _package_body, _save, store

from kiro_crew.artifact_store.dashboard_package import parse_package

__all__ = ["store"]  # the fixture, imported so pytest finds it here

_SRC = "def refresh(ctx):\n    ctx.crew_log_append('ci', {'state': 'green'})\n"
_REFRESH = [{"type": "ci", "every_min": 10, "script": _SRC}]
_SUMMARY = [{"name": "ci_summary", "from": ["ci"], "prompt": "Say whether CI is healthy."}]


@pytest.mark.asyncio
async def test_summaries_sent_without_refresh_are_checked_against_the_stored_refresh(
    monkeypatch, store
):
    async with _client(monkeypatch) as client:
        assert (await _save(client, {**_package_body(), "refresh": _REFRESH})).status == 200
        [slug] = store.records
        resp = await _save(client, {**_package_body(), "summaries": _SUMMARY})
        assert resp.status == 200, await resp.text()
    stored = parse_package(store.records[slug].content)
    assert stored["refresh"] == _REFRESH and stored["summaries"] == _SUMMARY


@pytest.mark.asyncio
async def test_a_first_save_with_summaries_and_no_refresh_is_refused(monkeypatch, store):
    async with _client(monkeypatch) as client:
        resp = await _save(client, {**_package_body(), "summaries": _SUMMARY})
        body = await resp.json()
    assert resp.status == 400 and "not refresh types" in body["error"]
    assert store.records == {}


@pytest.mark.asyncio
async def test_a_refused_summary_on_a_stored_page_names_summaries_not_widgets(monkeypatch, store):
    async with _client(monkeypatch) as client:
        assert (await _save(client, _package_body())).status == 200  # no refresh, no widgets
        resp = await _save(client, {**_package_body(), "summaries": _SUMMARY})
        body = await resp.json()
    assert resp.status == 400 and "not refresh types" in body["error"]
    assert "widgets" not in body["error"] and "send summaries too" in body["error"]

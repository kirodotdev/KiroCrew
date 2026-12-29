"""A template Dashboard page, and the Bot's ``dashboard_fields`` tool, read the session
folds from the unit the LIVE session serves.

The package page already does (``member_dashboard._live_or_newest_unit``, pinned by
``test_dashboard_live_unit.py``): a slot that holds its live chain plus a later,
unrelated unit made "newest" pick the other unit, and the page showed 0.0 credits beside
94.1 recorded for the live session. The template page (``_render``) and the tool
(``_current_values``) read through ``read_fields``, which still asked for the newest
unit. The feed is stubbed at its seam with one value per unit, so each test reads which
unit's values came back.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from agent_panel_routes_helpers import (  # noqa: F401 -- fixtures are used by name
    _client,
    _crew_log_on,
    vetted_fixture,
)

from kiro_crew import dashboard_agentic, dashboard_feed
from kiro_crew.crew_log import projection, resolve
from kiro_crew.dashboard.handlers import agent_panel as routes
from kiro_crew.dashboard.handlers import member_dashboard as md
from kiro_crew.dashboard_templates import catalog, instance
from kiro_crew.dashboard_templates.manifest import parse_manifest

MEMBER = "Fleet Conductor"
SLUG = "fleet-conductor"
SLOT = "member-fleet-conductor.memory-member-fleet-conductor-0123"
#: The live chain's unit first, then a later unrelated chain the succession lists last.
UNITS = ("sess_live", "later-chain")
#: What each unit's ``usage`` fold says the session spent.
CREDITS = {"sess_live": 94.1, "later-chain": 0.0}

PAGE = '<div><b data-dashboard-field="credits"></b></div>'
MANIFEST = {
    "id": "live-unit-board",
    "version": 1,
    "title": "Live unit board",
    "description": "A template this test owns.",
    "source": "builtin",
    "fields": {"credits": {"type": "number", "source": {"fold": "usage", "path": "credits"}}},
}


@pytest.fixture
def units_read(monkeypatch, tmp_path):
    """The two chains on the Bot's slot, and the units a feed was opened on, in order."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    builtin = tmp_path / "builtin" / MANIFEST["id"]
    builtin.mkdir(parents=True)
    (builtin / "manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    (builtin / "template.html").write_text(PAGE, encoding="utf-8")
    monkeypatch.setattr(catalog, "builtin_dir", lambda: builtin.parent)
    monkeypatch.setattr(md, "_dashboard_slot", lambda member, slug: SLOT)
    monkeypatch.setattr(projection, "units_in_succession", lambda slot, **_k: UNITS)

    def live(sessions, key):
        return "sess_live" if sessions is not None and key == f"dashboard:{SLOT}" else ""

    monkeypatch.setattr(resolve, "unit_for_session_key", live)
    opened: list[str] = []

    class PerUnitFeed:
        def __init__(self, slot, session_unit="", panel_record=None):
            self.unit = session_unit
            opened.append(session_unit)

        def subscribe(self, manifest, agentic=False):
            return []

        def wait_for_primes(self, *_a):
            pass

        def read(self, manifest, agentic=None):
            return dashboard_feed.FieldRead(fields={"credits": CREDITS[self.unit]})

        def unsubscribe(self):
            pass

    monkeypatch.setattr(dashboard_feed, "DashboardFeed", PerUnitFeed)
    instance.adopt(SLUG, MANIFEST["id"])
    return opened


def _island(rendered: str) -> dict:
    blob = rendered.split('id="kirocrew-dashboard-data">', 1)[1].split("</script>", 1)[0]
    return json.loads(blob)


def test_the_template_page_draws_the_live_sessions_values_not_a_later_chains(units_read):
    state = SimpleNamespace(sessions=object(), _slots={})

    rendered = md._render(SLUG, MEMBER, instance.read(SLUG), state=state)

    assert rendered is not None
    # One page read, from the live session's unit, so the page shows what it spent.
    assert units_read == ["sess_live"], units_read
    assert _island(rendered)["fields"]["credits"] == 94.1


def test_with_no_live_session_the_page_still_reads_the_newest_unit(units_read):
    # No gateway state at all, and a state with no live session, both read the newest
    # unit, as before.
    md._render(SLUG, MEMBER, instance.read(SLUG), state=None)
    md._render(SLUG, MEMBER, instance.read(SLUG), state=SimpleNamespace(sessions=None))
    assert units_read == ["later-chain", "later-chain"]


@pytest.mark.asyncio
async def test_the_dashboard_fields_tool_reports_the_live_sessions_values(
    units_read, vetted, monkeypatch
):
    """What the Bot is shown is what its tab draws, on the same slot."""
    inst = dashboard_agentic.Instance(manifest=parse_manifest(dict(MANIFEST)), instance_version=1)
    monkeypatch.setattr(routes, "read_instance", lambda _slug, _crew: inst)
    async with _client() as c:
        resp = await c.get(
            "/api/agent-panel/dashboard/fields", headers={"X-Session-Key": "dashboard:chat-1"}
        )
        assert resp.status == 200, await resp.text()
        rows = {row["field"]: row for row in (await resp.json())["fields"]}

    assert units_read == ["sess_live"], units_read
    assert rows["credits"]["summary"] == "94.1"

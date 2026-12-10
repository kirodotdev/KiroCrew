"""A package field bound to the ``panel`` fold shows what the crewmate published.

A package's model may source a field from ``{"fold": "panel", "path": "data.<key>"}``
(``PACKAGE_FOLD_NAMES`` admits it). The feed resolves such a field against the reader's
OWN panel record, which its caller hands in (``DashboardFeed(panel_record=...)``).
``member_dashboard.read_fields`` -- the turn block's read -- hands it in; the live page
the Dashboard tab is served from must hand in the same record, or the tab dims the
cell as missing while the Bot is told the field resolves.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from member_dashboard_package_route_helpers import wired_fixture  # noqa: F401
from member_dashboard_package_route_helpers import CREW, PATH, SLUG, _call, _publish, _request

from kiro_crew import agent_panel
from kiro_crew.artifact_store import dashboard_package as dp
from kiro_crew.dashboard.handlers import member_dashboard as md
from kiro_crew.dashboard.handlers import member_dashboard_fields as mdf

PAGE = '<p data-dashboard-field="note"></p><p data-dashboard-field="goal"></p>'


def _package() -> dict[str, Any]:
    return dp.validate_package(
        {
            "kind": "dashboard",
            "bound_to": f"crewmate:{SLUG}",
            "model": {
                "types": {
                    "note": {
                        "type": "text",
                        "label": "Note",
                        "source": {"fold": "panel", "path": "data.note"},
                    },
                    "goal": {
                        "type": "text",
                        "label": "Goal",
                        "source": {"fold": "work", "path": "conductor.goal"},
                    },
                }
            },
            "view": {"html": PAGE},
            "theme": {"tokens": {}},
        }
    )


def _island(body: Any) -> dict[str, Any]:
    page = body["rendered_html"]
    return json.loads(page.split('id="kirocrew-dashboard-data">', 1)[1].split("</script>", 1)[0])


@pytest.mark.asyncio
async def test_a_published_panel_value_reaches_the_tab_as_the_turn_block_reads_it(
    wired: Any,
) -> None:
    agent_panel.publish(SLUG, template="default", data={"note": "shipped v2"}, crew=CREW)
    wired.store.content = dp.dump_package(_package())

    # What the Bot is told: the turn block's read resolves the field.
    told = md.read_fields(SLUG, CREW, mdf.package_manifest(_package()))
    assert told.fields.get("note") == "shipped v2"
    assert "note" not in told.missing

    # What the person sees: the tab's first paint.
    status, body = await _call(md.api_member_dashboard, _request(wired.app, "GET", PATH))
    assert status == 200
    read = _island(body)
    assert read["fields"].get("note") == "shipped v2", read
    assert "note" not in read["missing"], read

    # And a push for another field does not dim it afterwards.
    _publish("work", {"conductor": {"goal": "ship"}, "items": []}, 1)
    patches = [data for kind, data in wired.frames if kind == mdf.FIELD_FRAME]
    assert patches, "the work move sent no frame"
    assert all("note" not in frame["read"]["missing"] for frame in patches), patches

    # A refetch after a second publish shows the new value.
    agent_panel.publish(SLUG, template="default", data={"note": "shipped v3"}, crew=CREW)
    (page,) = wired.app["member_dashboard_live_pages"].values()
    again = page.refetch()
    assert again["fields"].get("note") == "shipped v3", again
    assert "note" not in again["missing"], again


@pytest.mark.asyncio
async def test_a_relay_teammates_read_is_not_handed_the_owners_panel(
    wired: Any, _floor_monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_panel.publish(SLUG, template="default", data={"note": "shipped v2"}, crew=CREW)
    wired.store.content = dp.dump_package(_package())
    _floor_monkeypatch.setattr(md, "_teammate_reader", AsyncMock(return_value=True))

    status, body = await _call(md.api_member_dashboard, _request(wired.app, "GET", PATH))
    assert status == 200
    read = _island(body)
    # The teammate's one-shot read keeps the empty record it always had.
    assert "note" not in read["fields"], read
    assert "note" in read["missing"], read

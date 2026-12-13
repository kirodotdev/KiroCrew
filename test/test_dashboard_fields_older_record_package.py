"""``dashboard_fields`` lists the Model ``dashboard_write`` checks, on an older record too.

A record written before packages were pinned -- or no record at all, a Bot that never
adopted or applied a page -- keeps the OLDER rule: the page in force is the package bound
to the crewmate that a person cut a version of (``dashboard_package._from_package``,
``member_dashboard.package_for_reader``). The page draws it, ``dashboard_write`` checks a
write against its Model, and the ``[DASHBOARD]`` turn block names its fields. The field
read must list that same Model, or a Bot told by its turn block to "call
dashboard_fields" is told it has no page, or another page's fields.

Driven over HTTP through the real routes, artifact store, instance store and shipped
template catalog, in a throwaway data home.
"""

from __future__ import annotations

import pytest
from agent_panel_routes_helpers import (  # noqa: F401 -- fixtures are used by name
    SLUG,
    _client,
    _crew_log_on,
    vetted_fixture,
)

from kiro_crew import artifacts, dashboard_agentic
from kiro_crew.artifact_store import dashboard_package as dp
from kiro_crew.dashboard_templates import instance

pytestmark = pytest.mark.asyncio

FIELDS_PATH = "/api/agent-panel/dashboard/fields"
WRITE_PATH = "/api/agent-panel/dashboard/write"
HEADERS = {"X-Session-Key": "dashboard:chat-1"}


@pytest.fixture(autouse=True)
def _home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    # The default store keeps the root it was built on, so build this test's own.
    _floor_monkeypatch.setattr(artifacts, "_default_store", None)


def _package(field: str) -> str:
    return dp.dump_package(
        dp.validate_package(
            {
                "kind": "dashboard",
                "bound_to": f"crewmate:{SLUG}",
                "model": {
                    "types": {
                        field: {"type": "text", "label": "Status", "source": {"agentic": True}}
                    }
                },
                "view": {"html": f'<p data-dashboard-field="{field}"></p>'},
                "theme": {"tokens": {}},
            }
        )
    )


def _person_cut_package() -> None:
    """The Bot's saved page, then a version a PERSON cut (an edit in the artifact view)."""
    from kiro_crew.artifacts import get_default_store

    store = get_default_store()
    art = store.create(
        name=f"{SLUG} dashboard",
        content=_package("status"),
        kind="dashboard",
        description="This Bot's own Dashboard page.",
    )
    current = store.get(art.slug, assign_token=True)
    store.update(
        art.slug,
        content=_package("status_line"),
        actor="user",
        snapshot=True,
        snapshot_token=current.content_token,
    )


async def test_the_field_list_names_the_model_the_write_is_checked_against(vetted):
    # NO instance record: the Bot never adopted a template or applied a page, so the
    # older rule holds (`instance.keeps_older_package_rule`).
    assert instance.keeps_older_package_rule(instance.read(SLUG))
    _person_cut_package()
    # The page in force is the person-cut package: the turn block names its field ...
    block = dashboard_agentic.turn_block(SLUG)
    assert "the page you saved with dashboard_save" in block, block
    assert "Fields you write: status_line." in block, block

    async with _client() as c:
        # ... and the write is checked against its Model: the field is accepted.
        wrote = await c.post(
            WRITE_PATH, json={"field": "status_line", "value": "ok"}, headers=HEADERS
        )
        assert wrote.status == 200, await wrote.text()

        resp = await c.get(FIELDS_PATH, headers=HEADERS)
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    listed = sorted(row["field"] for row in body["fields"])
    assert body["template"] is not None, "dashboard_fields says the Bot has no page"
    assert listed == ["status_line"], listed
    assert body["agentic"] == ["status_line"], body["agentic"]

"""``dashboard_templates`` says which page a Bot is on now: it must name the page in force.

The tool's description promises the listing says "which one it is on now", and the
reply marks that row ``(ON NOW)`` and adds "your Bot is on `<id>`". The answer has to be
the page the person's Dashboard tab draws -- the same page the ``[DASHBOARD]`` turn
block names (``dashboard_agentic.turn_block``) -- and not the template copy the instance
record keeps beside a pinned package, nor nothing for an unadopted Bot whose tab draws
the shipped page named for it.

Built through the real instance store, the real catalog scan and the real package
gate, in a throwaway data home.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew import artifacts, dashboard_agentic
from kiro_crew.artifact_store import dashboard_package as dp
from kiro_crew.dashboard.handlers import agent_panel as routes
from kiro_crew.dashboard_templates import catalog, instance

SLUG = "on-now-crew"


def _template(root, tid: str, title: str) -> None:
    directory = root / tid
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(
        json.dumps(
            {
                "id": tid,
                "version": 1,
                "title": title,
                "description": f"{title}, a page these tests own.",
                "source": "builtin",
                "fields": {
                    "shown": {"type": "number", "source": {"fold": "usage", "path": "credits"}}
                },
            }
        ),
        encoding="utf-8",
    )
    (directory / "template.html").write_text(
        '<p data-dashboard-field="shown"></p>', encoding="utf-8"
    )


@pytest.fixture(autouse=True)
def _env(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    # The default store keeps the root it was built on, so build this test's own: a
    # package another test bound to this slug must not read as this Bot's page.
    _floor_monkeypatch.setattr(artifacts, "_default_store", None)
    root = tmp_path / "builtin"
    _template(root, "fixture-board", "Fixture board")
    _template(root, "fixture-plain", "Fixture plain")
    # The shipped page NAMED FOR this crewmate, the way `kirocrew-conductor` gets its
    # board: an unadopted crewmate with this slug is shown it (`default_instance`).
    _template(root, SLUG, "On-now crew board")
    _floor_monkeypatch.setattr(catalog, "builtin_dir", lambda: root)


def _own_package() -> str:
    return dp.dump_package(
        dp.validate_package(
            {
                "kind": "dashboard",
                "bound_to": f"crewmate:{SLUG}",
                "model": {
                    "types": {
                        "status": {
                            "type": "text",
                            "label": "Status",
                            "source": {"agentic": True},
                        }
                    }
                },
                "view": {"html": '<p data-dashboard-field="status"></p>'},
                "theme": {"tokens": {}},
            }
        )
    )


def _marked(body: dict[str, Any]) -> list[str]:
    return [row["id"] for row in body["templates"] if row.get("current")]


def test_a_template_page_is_marked_on_now() -> None:
    """The control: a template the Bot adopted is the one marked."""
    instance.adopt(SLUG, "fixture-plain")
    body = routes._templates_for_agent(SLUG, "")
    assert body["current_template_id"] == "fixture-plain"
    assert _marked(body) == ["fixture-plain"]


def test_a_bots_own_applied_page_marks_no_template_on_now() -> None:
    """After `dashboard_apply` of the Bot's own saved page, no template is on screen.

    The record keeps a template copy beside the pin (`instance.apply_package`), and that
    copy's id is what the listing reported: the Bot was told it is on `fixture-board`
    while its tab draws the page it composed.
    """
    instance.adopt(SLUG, "fixture-board")
    instance.apply_package(
        SLUG, package_slug="on-now-crew-dashboard", package_version=1, content=_own_package()
    )
    # The page in force is the package: the turn block says so.
    assert "the page you saved with dashboard_save" in dashboard_agentic.turn_block(SLUG)

    body = routes._templates_for_agent(SLUG, "")
    assert body["current_template_id"] == "", body["current_template_id"]
    assert _marked(body) == []


def test_an_unadopted_bot_is_told_the_page_named_for_it() -> None:
    """A Bot that never adopted a page is shown the shipped page named for it."""
    assert instance.read(SLUG).state == instance.STATE_EMPTY
    # The page in force is the one named for it: the turn block says so.
    assert f"template {SLUG} v1" in dashboard_agentic.turn_block(SLUG)

    body = routes._templates_for_agent(SLUG, "")
    assert body["current_template_id"] == SLUG, body["current_template_id"]
    assert _marked(body) == [SLUG]

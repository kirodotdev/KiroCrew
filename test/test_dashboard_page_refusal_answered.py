"""A refusal for having no page is answered once a write to that field lands.

A Bot with no page of its own (the suggestions page, or a saved package it has not
applied yet) that calls ``dashboard_write`` is refused ``no_instance``: "this Bot has
no dashboard package yet ... create one". The refusal goes in its mistake book. Once it
has a page and the same write is ACCEPTED, the book must not keep handing that lesson
back on every ``dashboard_fields`` read as if it were still true.

Driven through the real write and field routes, the real mistake fold and the real
correction; the page store is the registry seam the other route tests use. No gateway.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest
from agent_panel_routes_helpers import (  # noqa: F401 -- fixtures are used by name
    SLUG,
    _client,
    _crew_log_on,
    vetted_fixture,
)

from kiro_crew import dashboard_agentic
from kiro_crew.crew_log import projection as crew_log_projection

FIELDS_PATH = "/api/agent-panel/dashboard/fields"
WRITE_PATH = "/api/agent-panel/dashboard/write"
HEADERS = {"X-Session-Key": "dashboard:chat-1"}

#: The page named for the Bot once it has one: one agentic field, one fold field.
PAGE_MANIFEST = {
    "id": "the-default",
    "version": 1,
    "title": "The default",
    "description": "What the Bot renders before it adopts anything",
    "source": "builtin",
    "fields": {
        "for_you": {"type": "array", "source": {"agentic": True}},
        "entries": {"type": "number", "source": {"fold": "work", "path": "count"}},
    },
}


def _unadopted(monkeypatch, *, has_page: bool) -> None:
    """A Bot that adopted nothing, with or without a page to fall back to.

    The registry seam ``test_agent_panel_routes_dashboard`` uses: ``has_page=False`` is
    ``default_instance`` answering ``None`` (the suggestions page), ``True`` a page that
    declares ``for_you``.
    """
    empty = SimpleNamespace(slug=SLUG, instance_version=0, state="empty", manifest={})
    page = SimpleNamespace(
        slug=SLUG, instance_version=0, state="empty", manifest=dict(PAGE_MANIFEST)
    )
    store = SimpleNamespace(
        read=lambda _slug: empty,
        default_instance=lambda _slug: page if has_page else None,
        STATE_LIVE="live",
        STATE_STALE="stale",
        STATE_EMPTY="empty",
    )
    monkeypatch.setitem(sys.modules, "kiro_crew.dashboard_templates.instance", store)
    import kiro_crew.dashboard_templates as templates_pkg

    monkeypatch.setattr(templates_pkg, "instance", store, raising=False)


@pytest.mark.asyncio
async def test_a_no_page_refusal_is_answered_by_the_write_that_lands(vetted, monkeypatch):
    # No page yet: the write is refused for having none, and the refusal is recorded.
    _unadopted(monkeypatch, has_page=False)
    async with _client() as c:
        refused = await c.post(WRITE_PATH, json={"field": "for_you", "value": []}, headers=HEADERS)
        assert refused.status == 400, await refused.text()
        assert (await refused.json())["code"] == "no_instance"

        # The page now exists and declares the field: the same write lands.
        _unadopted(monkeypatch, has_page=True)
        accepted = await c.post(
            WRITE_PATH, json={"field": "for_you", "value": ["approve the plan"]}, headers=HEADERS
        )
        assert accepted.status == 200, await accepted.text()

        crew_log_projection.forget_slot_folds()
        listed = await c.get(FIELDS_PATH, headers=HEADERS)
        assert listed.status == 200, await listed.text()
        body = await listed.json()

    rows = {row["field"]: row for row in body["fields"]}
    assert rows["for_you"]["written"] is True, rows["for_you"]
    open_lessons = [
        row
        for row in body["mistakes"]
        if row["field"] == "for_you" and row["code"] == "no_instance" and "use_instead" not in row
    ]
    # An open group here says "this Bot has no dashboard package yet" beside the value
    # it just wrote, on every read.
    assert open_lessons == [], open_lessons


@pytest.mark.parametrize("state", ["empty", "error", "a-state-this-gateway-does-not-know"])
def test_every_page_refusal_is_answered_by_the_same_field_only(state):
    refused = dashboard_agentic.package_refusal(state, "", "for_you")
    assert refused is not None
    book = {"groups": [{"code": refused.code, "field": "for_you", "count": 1}]}

    answered = dashboard_agentic.correction_entry("for_you", book)
    assert answered is not None and answered["corrects"] == ["for_you"], answered
    # A write to ANOTHER field says nothing about whether the page declares this one.
    assert dashboard_agentic.correction_entry("health", book) is None

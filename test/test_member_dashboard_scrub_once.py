"""A crewmate Dashboard read scrubs its page once, and the frame's page stays the catalog's.

Same route as ``test_member_dashboard_routes.py``, split out for the file-line cap; the
autouse ``_env`` fixture, ``_client`` / ``_q`` and the fixture page are imported from
there.
"""

from __future__ import annotations

import json

import pytest

# Imported for their side effects on this module: ``_env`` is autouse, so importing
# its name binds it here and pytest runs it for every test below; ``_client`` / ``_q``
# are the request helpers the tests call.
from test_member_dashboard_routes import (  # noqa: F401
    MEMBER,
    PAGE,
    SLUG,
    _client,
    _env,
    _q,
)

from kiro_crew.dashboard.handlers import member_dashboard as routes
from kiro_crew.dashboard_templates import instance


@pytest.fixture
def scrubbed(monkeypatch):
    """Every text the page scrub is handed, in call order."""
    seen: list[str] = []
    real = routes._template_text_safe

    def counting(text: str) -> str:
        seen.append(text)
        return real(text)

    monkeypatch.setattr(routes, "_template_text_safe", counting)
    return seen


@pytest.mark.asyncio
@pytest.mark.parametrize("staged", [False, True], ids=["live", "preview"])
async def test_a_composed_read_scrubs_its_page_once(scrubbed, staged):
    """The record's copy IS the catalog page while the record is current, so the scrub the
    body already paid for is the one the composed page uses."""
    if staged:
        instance.stage_preview(SLUG, template_id="fixture-board")
    else:
        instance.adopt(SLUG, "fixture-board", session_id="")
    async with _client() as client:
        resp = await client.get(_q("", **({"preview": "1"} if staged else {})))
        assert resp.status == 200, await resp.text()
        body = await resp.json()
    assert scrubbed.count(PAGE) == 1, "the same page was scrubbed more than once in one read"
    # The page the frame gets is the one a read that scrubs the catalog page itself composes.
    record = routes._preview_record(SLUG) if staged else instance.read(SLUG)
    assert body["rendered_html"] == routes._render(SLUG, MEMBER, record)


def test_a_stored_copy_that_differs_never_lends_the_frame_its_scrub(scrubbed):
    """The stored copy is writable, so its scrub stands in only for the very same text."""
    instance.adopt(SLUG, "fixture-board", session_id="")
    path = routes.instance.instance_dir(SLUG) / "instance.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["html"] = raw["html"] + "<p>appended</p>"
    path.write_text(json.dumps(raw), encoding="utf-8")
    record = instance.read(SLUG)

    rendered = routes._render(
        SLUG, MEMBER, record, scrubbed=(record.html, "<p>the stored copy</p>")
    )

    assert rendered is not None
    assert "the stored copy" not in rendered
    assert 'data-dashboard-field="credits"' in rendered, "the catalog page was not composed"
    assert PAGE in scrubbed, "the catalog page was not scrubbed on its own"

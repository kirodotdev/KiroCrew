"""learn_list and learn_remove name a memory provider that could not answer.

When an app's memory provider replaces Crew's memory, ``/api/lessons`` hands the call
to ``memory_provider.lesson_routes``. A provider that cannot answer gives the list
``lessons_withheld: provider_unavailable`` and the delete ``ok: false`` with
``reason: provider_unavailable`` (or ``too_many_lessons`` past the scan bound), "so the
agent can retry". The tools must not read those as "No lessons saved." and
"nothing matches": the lessons are still stored and still matched.

Driven through the real routes against the fixture provider app, as
``test_memory_provider_replace.py`` drives them; only the HTTP hop to the gateway is
replaced by handing the route's body to the tool.
"""

from __future__ import annotations

import json

import pytest
from member_memory_helpers import env  # noqa: F401 -- the fixture is requested by name
from member_memory_helpers import make_request
from memory_provider_helpers import FIXTURE_ID, fixture_provider, set_provider

from kiro_crew.dashboard.handlers import cron_lessons

pytestmark = pytest.mark.xdist_group("memory_provider")

STORE = "member-alice"
SESSION = "dashboard:alice"
RULE = "Prefer tabs over spaces in this repo."


@pytest.fixture
def served(monkeypatch, tmp_path, env):  # noqa: F811 -- the imported fixture
    env.state.push_refresh = lambda *_a: None
    env.state._background_tasks = set()
    with fixture_provider(monkeypatch, tmp_path / "provider.json") as fixture:
        fixture.env = env
        yield fixture


def _lesson(served, body, method="POST"):
    return make_request(
        served.env.state, "/api/lessons", method=method, body=body, internal=True, session=SESSION
    )


@pytest.mark.asyncio
async def test_an_unavailable_provider_is_not_reported_as_no_lessons(served, monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import learn

    set_provider("replace", FIXTURE_ID)
    saved = json.loads(
        (await cron_lessons.api_lessons_create(_lesson(served, {"rule": RULE}))).text
    )
    assert saved["ok"] is True and [i["text"] for i in served.items(STORE)] == [RULE]

    # The provider app stops answering; the lesson is still stored in it.
    served.health.port = None
    listed = json.loads(
        (
            await cron_lessons.api_lessons(
                make_request(served.env.state, "/api/lessons", internal=True, session=SESSION)
            )
        ).text
    )
    removed = json.loads(
        (await cron_lessons.api_lessons_delete(_lesson(served, {"rule": "tabs"}, "DELETE"))).text
    )
    assert [i["text"] for i in served.items(STORE)] == [RULE]

    updated = json.loads(
        (
            await cron_lessons.api_lessons_update(
                _lesson(served, {"rule": RULE, "current": "always", "applies": "on_topic"}, "PATCH")
            )
        ).text
    )
    monkeypatch.setattr(mcp_core, "_get", lambda path, *a, **k: listed)
    monkeypatch.setattr(mcp_core, "_patch", lambda path, body=None, **k: updated)
    monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda *a: None)
    monkeypatch.setattr(mcp_core, "_delete", lambda path, body=None, **k: removed)

    listing = learn.learn_list("learn_list", {})
    assert listing != "No lessons saved.", listing
    assert "provider_unavailable" in listing

    answer = learn.learn_remove("learn_remove", {"query": "tabs"})
    assert "nothing matches" not in answer, answer
    assert answer.startswith("No lessons were removed") and "provider_unavailable" in answer

    retier = learn.learn_update(
        "learn_update", {"rule": RULE, "current": "always", "applies": "on_topic"}
    )
    # Not "this memory store cannot change a tier in place; use learn_remove and learn_add":
    # it can, and a remove and an add would both fail the same way right now.
    assert "learn_remove and learn_add" not in retier, retier
    assert "provider_unavailable" in retier


def test_a_remove_or_update_past_the_scan_bound_names_it(monkeypatch):
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import learn
    from kiro_crew.memory_provider.lesson_routes import TOO_MANY

    # ``lesson_routes``' answers when the store holds more lessons than one scan reads
    # (``_LIST_SCAN_MAX``): a match past the bound would stay, so nothing is changed.
    monkeypatch.setattr(
        mcp_core, "_delete", lambda path, body=None, **k: {"ok": False, "reason": TOO_MANY}
    )
    monkeypatch.setattr(
        mcp_core,
        "_patch",
        lambda path, body=None, **k: {"ok": False, "outcome": "unsupported", "reason": TOO_MANY},
    )
    monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda *a: None)

    answer = learn.learn_remove("learn_remove", {"query": "tabs"})
    assert "nothing matches" not in answer, answer
    assert answer.startswith("No lessons were removed") and TOO_MANY in answer

    retier = learn.learn_update(
        "learn_update", {"rule": RULE, "current": "always", "applies": "on_topic"}
    )
    assert "learn_remove and learn_add" not in retier, retier
    assert retier.startswith("No lesson was changed") and TOO_MANY in retier

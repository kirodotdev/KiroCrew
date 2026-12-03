"""The layout list a Bot's empty Dashboard tab browses (``member_dashboard_layouts``).

A read of the catalog as a card draws it. The route's gate is the dashboard read's own;
``test_member_dashboard_routes`` holds every handler on this surface to it by source, and
the cases here exercise it.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew import dashboard_frame
from kiro_crew.dashboard.handlers import member_dashboard as routes
from kiro_crew.dashboard.handlers import member_dashboard_layouts as layouts
from kiro_crew.dashboard_templates import catalog

MEMBER = "Fleet Conductor"
SLUG = "fleet-conductor"
PAGE = '<div><b data-dashboard-field="phase"></b></div>'


def _write(root, tid, description, source="builtin"):
    d = root / tid
    d.mkdir(parents=True)
    manifest = {
        "id": tid,
        "version": 1,
        "title": tid.replace("-", " ").title(),
        "description": description,
        "source": source,
        "fields": {"phase": {"type": "string", "source": {"agentic": True}}},
    }
    (d / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "template.html").write_text(PAGE, encoding="utf-8")


@pytest.fixture(autouse=True)
def _env(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    builtin = tmp_path / "builtin"
    _write(builtin, "pr-watch", "Why a pull request is still red, and who clears it. More.")
    _floor_monkeypatch.setattr(catalog, "builtin_dir", lambda: builtin)
    cfg = SimpleNamespace(agents={MEMBER: SimpleNamespace(member_id="")})
    _floor_monkeypatch.setattr(routes.KiroCrewConfig, "load", staticmethod(lambda: cfg))
    _floor_monkeypatch.setattr(routes.members_mod, "member_slug", lambda name, config=None: SLUG)
    _floor_monkeypatch.setattr(routes.members_mod, "validate_slug", lambda slug: slug)
    _floor_monkeypatch.setattr(routes.members_mod, "is_dispatchable_member_name", bool)
    _floor_monkeypatch.setattr(routes, "_member_names_for_slug", lambda cfg, slug: [MEMBER])
    _floor_monkeypatch.setattr(routes, "_deny_app_caller", _none)
    _floor_monkeypatch.setattr(routes, "require_owner_dashboard_request", _none)
    _floor_monkeypatch.setattr(routes, "_teammate_admitted", _false)
    yield


async def _none(*_a, **_k):
    return None


async def _false(*_a, **_k):
    return False


@asynccontextmanager
async def _client():
    app = web.Application()
    routes.register_member_dashboard_routes(app)
    c = TestClient(TestServer(app))
    await c.start_server()
    try:
        yield c
    finally:
        await c.close()


_URL = f"/api/members/{SLUG}/dashboard/layouts?member={MEMBER.replace(' ', '+')}"


@pytest.mark.asyncio
async def test_the_list_carries_what_a_card_draws_and_never_the_page():
    async with _client() as client:
        resp = await client.get(_URL)
        assert resp.status == 200
        body = await resp.json()
    assert body == {
        "layouts": [
            {
                "id": "pr-watch",
                "title": "Pr Watch",
                "question": "Why a pull request is still red, and who clears it.",
                "source": "builtin",
                "demo": False,
            }
        ]
    }


@pytest.mark.asyncio
async def test_a_non_owner_who_is_not_a_teammate_is_refused(_floor_monkeypatch):
    calls = []

    async def _deny(request, operation):
        calls.append(operation)
        return web.json_response({"error": "owner authorization required"}, status=403)

    _floor_monkeypatch.setattr(routes, "require_owner_dashboard_request", _deny)
    async with _client() as client:
        resp = await client.get(_URL)
    assert resp.status == 403
    assert calls == [layouts.OPERATION]


@pytest.mark.asyncio
async def test_a_request_without_a_member_is_refused_like_the_read():
    async with _client() as client:
        resp = await client.get(f"/api/members/{SLUG}/dashboard/layouts")
        assert resp.status == 400
        assert (await resp.json())["code"] == "missing_member"


def test_the_question_is_the_first_sentence_and_a_long_one_is_cut_on_a_word():
    assert layouts.question_of("Two charts over the same board. The rest.") == (
        "Two charts over the same board."
    )
    assert layouts.question_of("No full stop at all") == "No full stop at all"
    long = "word " * 80
    cut = layouts.question_of(long)
    assert len(cut) <= layouts.QUESTION_MAX
    assert cut.endswith("\u2026") and not cut.endswith(" \u2026")


# --------------------------------------------------------------------------- #
# the demos
# --------------------------------------------------------------------------- #

#: The SHIPPED pages, not the fixture's: these cases hold the repository's examples.
_SHIPPED = Path(catalog.__file__).parent / "builtin"

_TYPES = {"string": str, "number": (int, float), "array": list, "object": dict, "boolean": bool}


def _shipped_dirs():
    return sorted(p for p in _SHIPPED.iterdir() if p.is_dir())


@pytest.mark.parametrize("directory", _shipped_dirs(), ids=lambda p: p.name)
def test_every_shipped_page_has_an_example_holding_exactly_its_fields(directory):
    """A field added to a page without its example, or left behind in one, fails here."""
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    example = json.loads((directory / layouts.EXAMPLE_FILENAME).read_text(encoding="utf-8"))
    assert set(example["fields"]) == set(manifest["fields"])
    for name, spec in manifest["fields"].items():
        value = example["fields"][name]
        assert isinstance(value, _TYPES[spec["type"]]) and not isinstance(
            value, bool
        ), f"{directory.name}.{name} is {type(value).__name__}, its manifest says {spec['type']}"
    agentic = {n for n, spec in manifest["fields"].items() if spec["source"].get("agentic")}
    assert set(example.get("written_at") or {}) <= agentic
    question = example.get("question")
    assert (
        isinstance(question, str) and 0 < len(question) <= layouts.QUESTION_MAX
    ), f"{directory.name}'s example needs a short question for its card"
    layouts.load_example(directory)  # the anchor and every stamp parse


@pytest.mark.parametrize("directory", _shipped_dirs(), ids=lambda p: p.name)
def test_every_shipped_page_composes_over_its_example(directory, _floor_monkeypatch):
    _floor_monkeypatch.setattr(catalog, "builtin_dir", lambda: _SHIPPED)
    body = layouts.demo_body(directory.name, "en")
    assert f'id="{dashboard_frame._DATA_ELEMENT_ID}"' in body
    assert "<html" not in body, "the host frame builds the document; this is its body"


def test_an_example_keeps_its_gaps_and_moves_to_now(tmp_path):
    (tmp_path / layouts.EXAMPLE_FILENAME).write_text(
        json.dumps(
            {
                "anchor": "2026-01-01T12:00:00Z",
                "epoch_ms_keys": ["time"],
                "fields": {
                    "at": "2026-01-01T11:48:00Z",
                    "rows": [{"t": "2026-01-01T12:00:00Z"}],
                    # 2026-01-01T11:00:00Z in epoch milliseconds, and a count beside it.
                    "points": [{"time": 1767265200000, "count": 1767265200000}],
                },
                "last_user_at": "2026-01-01T11:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    now = datetime(2027, 6, 1, 9, 30, tzinfo=UTC)
    read = layouts.load_example(tmp_path, now)
    assert "anchor" not in read and "epoch_ms_keys" not in read
    moved_ms = int(datetime(2027, 6, 1, 8, 30, tzinfo=UTC).timestamp() * 1000)
    assert read["fields"] == {
        "at": "2027-06-01T09:18:00Z",
        "rows": [{"t": "2027-06-01T09:30:00Z"}],
        "points": [{"time": moved_ms, "count": 1767265200000}],
    }
    assert read["last_user_at"] == "2027-06-01T08:30:00Z"


@pytest.mark.asyncio
async def test_the_demo_route_serves_a_built_in_page_over_its_example(tmp_path):
    builtin = catalog.builtin_dir() / "pr-watch"
    (builtin / layouts.EXAMPLE_FILENAME).write_text(
        json.dumps(
            {
                "question": "Which lanes are red?",
                "anchor": "2026-01-01T12:00:00Z",
                "fields": {"phase": "Example phase"},
            }
        ),
        encoding="utf-8",
    )
    async with _client() as client:
        listed = await (await client.get(_URL)).json()
        assert listed["layouts"][0]["demo"] is True
        # The example's own line wins over the description's first sentence.
        assert listed["layouts"][0]["question"] == "Which lanes are red?"
        resp = await client.get(_demo("pr-watch"))
        assert resp.status == 200
        body = await resp.json()
    assert body["template_id"] == "pr-watch"
    assert "Example phase" in body["html"]


@pytest.mark.asyncio
async def test_a_page_without_an_example_or_an_unknown_id_has_no_demo():
    async with _client() as client:
        for tid in ("pr-watch", "no-such-page", "..%2Fsecrets"):
            resp = await client.get(_demo(tid))
            assert resp.status == 404, tid
            assert (await resp.json())["code"] == "no_demo"


def _demo(tid: str) -> str:
    return f"/api/members/{SLUG}/dashboard/layouts/{tid}/demo?member={MEMBER.replace(' ', '+')}"

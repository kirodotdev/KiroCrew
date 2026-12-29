"""A memory document save whose text has no UTF-8 form answers a coded 400.

JSON allows an escaped half of a surrogate pair (``"\\ud83d"``); ``json.loads`` returns it
as a ``str`` that UTF-8 cannot encode. ``PUT /api/memory/preferences``, ``/projects`` and
``/history`` answer that text with ``content_not_encodable`` on a plain store and on a
private one, submit one best-effort audit event for the rejected write, and the stored
document stays as it was. The requests go over HTTP through ``TestClient(TestServer(app))`` with a fixture
principal that presents the owner (the shape of ``test_memory_edit_api.py``), so a handler
that raises shows as a status the assertions read.

The last section drives the same routes with ``base``, the text a Save was started from:
a Save from an older text answers ``memory_document_changed`` and leaves the document.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import patch

import member_essential_context_helpers
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from member_memory_helpers import env as _member_env

from kiro_crew import memory as memory_store
from kiro_crew import vector_memory
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.config.sections import WorkspaceConfig
from kiro_crew.dashboard.handlers import memory as handlers
from kiro_crew.testing.synthetic_credentials import github_classic

# test_member_memory_api.py and test_memory_history_edit.py drive these handlers through
# the same plain-store ``env`` fixture and carry this group; this module joins it.
pytestmark = pytest.mark.xdist_group("member_memory_api")

plain_env = _member_env
private_env = member_essential_context_helpers.env
_close_skills_loaders = member_essential_context_helpers._close_skills_loaders

CODED = {"error": "content is not valid UTF-8 text", "code": "content_not_encodable"}
ROUTES = ("/api/memory/preferences", "/api/memory/projects", "/api/memory/history")
OPERATIONS = dict(zip(ROUTES, ("preferences.write", "projects.write", "history.write")))
HEADERS = {"Content-Type": "application/json", "X-Session-Key": "dashboard:ui"}
CREDENTIAL = github_classic(seed=47)

LONE_TEXTS = {
    "lone-high": json.loads('"notes \\ud83d end"'),
    "lone-low": json.loads('"notes \\ude00 end"'),
}
# What the controls send, as the bytes on the wire: the whole emoji travels as UTF-8, the
# valid pair and the BMP edge characters travel as JSON escapes.
CONTROL_BODIES = {
    "whole-emoji": (
        json.dumps({"content": "notes \U0001f600 end"}, ensure_ascii=False).encode("utf-8"),
        "notes \U0001f600 end",
    ),
    "escaped-pair": (b'{"content": "notes \\ud83d\\ude00 end"}', "notes \U0001f600 end"),
    "bmp-edges": (b'{"content": "\\ud7ff\\ue000\\uffff"}', "\ud7ff\ue000\uffff"),
}


@web.middleware
async def _owner(request, handler):
    request["user"] = "owner"
    request["app"] = ""
    return await handler(request)


def _app(state) -> web.Application:
    app = web.Application(middlewares=[_owner])
    app["state"] = state
    app.router.add_route("*", "/api/memory/preferences", handlers.api_memory_preferences)
    app.router.add_route("*", "/api/memory/projects", handlers.api_memory_projects)
    app.router.add_route("*", "/api/memory/history", handlers.api_memory_history)
    return app


@pytest.fixture(params=["plain", "private"])
def target(request):
    """The state and the ``store`` query of one store kind."""
    if request.param == "plain":
        env = request.getfixturevalue("plain_env")
        memory = env.state.context_builder.memory
        return SimpleNamespace(state=env.state, query={}, memory=memory)
    env = request.getfixturevalue("private_env")
    # The private store's history document is the row for today's local date, read on
    # every GET; a frozen clock keeps a test's PUT and its later GET on the same day.
    request.getfixturevalue("manual_clock").install(
        request.getfixturevalue("monkeypatch"), vector_memory, time=False, datetime=True
    )
    cfg = KiroCrewConfig.load()
    cfg.workspaces["writer-project"] = WorkspaceConfig(dir=str(env.project))
    cfg.agents["writer"].workspace = "writer-project"
    cfg.save()
    state = SimpleNamespace(
        context_builder=env.builder,
        owner_id="owner",
        conversation_log=None,
        sessions=None,
        _restricted_keys=set(),
        _slots={},
        _store_markdown={env.store: env.memory},
    )
    return SimpleNamespace(state=state, query={"store": env.store}, memory=env.memory)


async def _put(client, path, query, raw):
    """The status and the JSON (or the raw text) a PUT answers; a 5xx comes back as data."""
    resp = await client.put(path, params=query, data=raw, headers=HEADERS)
    text = await resp.text()
    try:
        return resp.status, json.loads(text)
    except ValueError:
        return resp.status, text


async def _content(client, path, query):
    resp = await client.get(path, params=query, headers=HEADERS)
    return (await resp.json()).get("content")


def _body(text) -> bytes:
    return json.dumps({"content": text}).encode()


def _rejected_events(sel) -> list[dict]:
    """The audit events the handler submitted with ``outcome="rejected"``."""
    calls = sel.return_value.log_api_access.call_args_list
    return [call.kwargs for call in calls if call.kwargs.get("outcome") == "rejected"]


@pytest.mark.asyncio
@pytest.mark.parametrize("label", sorted(LONE_TEXTS))
@pytest.mark.parametrize("path", ROUTES)
async def test_lone_surrogate_is_a_coded_400_and_the_document_is_untouched(target, path, label):
    async with TestClient(TestServer(_app(target.state))) as client:
        assert await _put(client, path, target.query, _body("seed text")) == (200, {"ok": True})
        before = await _content(client, path, target.query)

        with patch("kiro_crew.dashboard.handlers.memory._sel") as sel:
            answer = await _put(client, path, target.query, _body(LONE_TEXTS[label]))

        assert answer == (400, CODED)
        assert _rejected_events(sel) == [
            {
                "caller": "dashboard:ui",
                "operation": OPERATIONS[path],
                "outcome": "rejected",
                "source": "dashboard",
                "resources": "content_not_encodable",
            }
        ]
        assert await _content(client, path, target.query) == before
        assert await _put(client, path, target.query, _body("next text")) == (200, {"ok": True})
        assert "next text" in await _content(client, path, target.query)


def _seed_credential(memory) -> None:
    """Seed a made-up credential into preferences, projects and today's history."""
    memory.write_preferences(f"# User Preferences\n\ntoken {CREDENTIAL}\n")
    memory.write_projects(f"# Active Projects\n\ntoken {CREDENTIAL}\n")
    memory.write_today_history(
        f"token {CREDENTIAL}\n",
        expected_baseline=memory.read_editable_history(),
        validate_current=lambda _current: None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ROUTES)
async def test_lone_surrogate_on_a_read_only_document_is_judged_by_its_text(plain_env, path):
    memory = plain_env.state.context_builder.memory
    await asyncio.to_thread(_seed_credential, memory)
    async with TestClient(TestServer(_app(plain_env.state))) as client:
        shown = await (await client.get(path, headers=HEADERS)).json()
        assert shown["content_redacted"] is True

        answer = await _put(client, path, {}, _body(LONE_TEXTS["lone-high"]))

        assert answer == (400, CODED)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ROUTES)
async def test_control_read_only_document_keeps_its_other_refusals(plain_env, path):
    """Control: a number as content and an ordinary text keep their answers on that document."""
    await asyncio.to_thread(_seed_credential, plain_env.state.context_builder.memory)
    async with TestClient(TestServer(_app(plain_env.state))) as client:
        number = await _put(client, path, {}, _body(7))
        ordinary = await _put(client, path, {}, _body("notes plain end"))

        assert number[0] == 400
        assert number[1]["code"] == "invalid_memory_content"
        assert ordinary[0] == 409
        assert ordinary[1]["code"] == "memory_document_redacted"


def _store_bytes_that_are_not_utf8(memory, monkeypatch) -> dict:
    """Write the byte 0xFF into the three stored files; returns each route's file."""
    today = memory._today_history_file()
    monkeypatch.setattr(memory, "_today_history_file", lambda: today)
    files = dict(zip(ROUTES, (memory._preferences_file, memory._projects_file, today)))
    for stored in files.values():
        stored.parent.mkdir(parents=True, exist_ok=True)
        stored.write_bytes(b"\xff")
    return files


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ROUTES)
async def test_lone_surrogate_on_a_file_that_is_not_utf8_is_judged_by_its_text(
    plain_env, monkeypatch, path
):
    files = _store_bytes_that_are_not_utf8(plain_env.state.context_builder.memory, monkeypatch)
    async with TestClient(TestServer(_app(plain_env.state))) as client:
        answer = await _put(client, path, {}, _body(LONE_TEXTS["lone-high"]))

        assert answer == (400, CODED)
        assert files[path].read_bytes() == b"\xff"


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ROUTES)
async def test_control_file_that_is_not_utf8_keeps_its_other_refusals(plain_env, monkeypatch, path):
    """Control: a number as content and an ordinary text keep their answers on that file."""
    files = _store_bytes_that_are_not_utf8(plain_env.state.context_builder.memory, monkeypatch)
    refusal = (
        (503, "store_unavailable") if path == ROUTES[2] else (409, "memory_document_undecodable")
    )
    async with TestClient(TestServer(_app(plain_env.state))) as client:
        number = await _put(client, path, {}, _body(7))
        ordinary = await _put(client, path, {}, _body("notes plain end"))

        assert (number[0], number[1]["code"]) == (400, "invalid_memory_content")
        assert (ordinary[0], ordinary[1]["code"]) == refusal
        assert files[path].read_bytes() == b"\xff"


@pytest.mark.asyncio
@pytest.mark.parametrize("label", sorted(CONTROL_BODIES))
@pytest.mark.parametrize("path", ROUTES)
async def test_control_text_with_a_utf8_form_is_saved(target, path, label):
    """Control: a whole emoji, an escaped valid pair and the BMP edge characters save."""
    raw, expected = CONTROL_BODIES[label]
    async with TestClient(TestServer(_app(target.state))) as client:
        assert await _put(client, path, target.query, raw) == (200, {"ok": True})
        assert expected in await _content(client, path, target.query)


# ── ``base``: the text a Save was started from ──

SEED = "# Active Projects\n\n- seed line\n"  # headed, so a projects Save adds no dated heading
OK = (200, {"ok": True})
CHANGED = (409, "memory_document_changed")


@pytest.fixture
def one_day(manual_clock, monkeypatch):
    """Freeze the plain store's clock too: "today" cannot roll over between a read and a Save."""
    manual_clock.install(monkeypatch, memory_store, time=False, datetime=True)


async def _save(client, path, query, content, **fields):
    """A Save as the Memory tab card sends it; answers the status and the code or the body."""
    raw = json.dumps({"content": content, **fields}).encode()
    status, answer = await _put(client, path, query, raw)
    return status, answer.get("code", answer)


def _write_outside(memory, path) -> None:
    """Change the document outside the editor: a chat turn, a pass, another tab."""
    if path == ROUTES[2]:
        return memory.append_history("other writer")
    stored = memory._projects_file if path == ROUTES[1] else memory._preferences_file
    stored.write_bytes(stored.read_bytes() + b"- other writer\n")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ROUTES)
async def test_save_from_an_older_text_is_refused_and_a_fresh_one_is_written(target, one_day, path):
    async with TestClient(TestServer(_app(target.state))) as client:
        assert await _save(client, path, target.query, SEED) == OK
        shown = await _content(client, path, target.query)
        await asyncio.to_thread(_write_outside, target.memory, path)
        winner = await _content(client, path, target.query)
        assert "other writer" in winner and "other writer" not in shown
        # Started from the older text: refused, and the newer text stays.
        stale = await _save(client, path, target.query, shown + "- stale edit\n", base=shown)
        assert stale == CHANGED
        assert await _content(client, path, target.query) == winner
        # After a reload the editor starts from the newer text: written, twice in a row.
        assert await _save(client, path, target.query, winner + "- first\n", base=winner) == OK
        second = await _content(client, path, target.query)
        assert await _save(client, path, target.query, second + "- last\n", base=second) == OK
        final = await _content(client, path, target.query)
        assert all(text in final for text in ("other writer", "- first", "- last"))
        # The text the first written Save started from is two Saves old by now.
        assert await _save(client, path, target.query, winner + "- late\n", base=winner) == CHANGED
        assert await _content(client, path, target.query) == final


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("fields", [{}, {"base": None}], ids=["absent", "null"])
async def test_save_without_a_base_replaces_the_document_as_before(target, one_day, path, fields):
    async with TestClient(TestServer(_app(target.state))) as client:
        assert await _save(client, path, target.query, SEED) == OK
        shown = await _content(client, path, target.query)
        await asyncio.to_thread(_write_outside, target.memory, path)
        assert await _save(client, path, target.query, shown + "- no base\n", **fields) == OK
        saved = await _content(client, path, target.query)
        assert "- no base" in saved and "other writer" not in saved


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ROUTES)
@pytest.mark.parametrize("base", [0, False, [], {}], ids=["zero", "false", "list", "object"])
async def test_base_that_is_not_text_is_refused_before_any_write(target, one_day, path, base):
    async with TestClient(TestServer(_app(target.state))) as client:
        assert await _save(client, path, target.query, SEED) == OK
        shown = await _content(client, path, target.query)
        refused = await _save(client, path, target.query, shown + "- never\n", base=base)
        assert refused == (400, "invalid_memory_content")
        assert await _content(client, path, target.query) == shown


@pytest.mark.asyncio
async def test_history_card_kept_open_past_midnight(target, one_day, manual_clock):
    """A private store shows today's text only, so the turn of the day changes it and the
    Save is refused. A plain store shows the last days as one text; here that text is the
    same on the next day, and the Save is written as on main."""
    path, private = ROUTES[2], bool(target.query)
    async with TestClient(TestServer(_app(target.state))) as client:
        assert await _save(client, path, target.query, SEED) == OK
        shown = await _content(client, path, target.query)
        manual_clock.advance(24 * 3600)
        next_day = await _content(client, path, target.query)
        assert (next_day != shown) == private
        late = await _save(client, path, target.query, shown + "- late\n", base=shown)
        assert late == (CHANGED if private else OK)
        assert not private or await _content(client, path, target.query) == next_day

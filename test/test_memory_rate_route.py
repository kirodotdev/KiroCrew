"""``memory_rate``: the tool, its gateway route, its refusals and the recall hint.

RFC ``docs/request-for-change/rfc-recall-reinforces.md``, section 11, row P1. A
rating is a memory write: wherever ``learn_add`` is refused, ``memory_rate`` is
refused the same way, stores nothing and moves no recall score.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from ephemeral_sessions_helpers import _make_state
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401 -- autouse
from memory_verdict_keys_helpers import _fixed_version_keys  # noqa: F401 -- autouse

from kiro_crew import mcp_core
from kiro_crew import memory_verdicts as mv
from kiro_crew.dashboard.handlers import memory_rate as route
from kiro_crew.mcp_tools import learn
from kiro_crew.vector_memory import create_member_database, open_member_database


@pytest.fixture(autouse=True)
def _one_rating_day(_floor_monkeypatch):
    """Every rating in this module reads one fixed UTC instant, so two ratings made by
    one test always share a day, whenever the test runs."""
    from datetime import datetime, timezone

    instant = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant

    _floor_monkeypatch.setattr(mv, "datetime", _Clock)


@pytest.fixture
def store(tmp_path):
    path = tmp_path / "member-alice" / "memory.db"
    create_member_database(path, member_id="alice", store_id="member-alice")
    tier = open_member_database(path, member_id="alice", store_id="member-alice")
    try:
        assert tier.set_semantic("project.db", "postgres 13", 0.9, "user_explicit") is None
        assert tier.set_semantic("project.db2", "postgres 14", 0.9, "user_explicit") is None
        mv.ensure_key(tier)
        yield tier
    finally:
        tier.close()


@pytest.fixture
def state(tmp_path, monkeypatch, store):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.cron._get_memory",
        MagicMock(return_value=MagicMock(vector_store=None)),
    )
    # The session's own store, as recall resolves it; the gates in front are real.
    monkeypatch.setattr(route, "resolve_lesson_memory_store", AsyncMock(return_value=("", None)))
    monkeypatch.setattr(route, "vector_memory_for_store", AsyncMock(return_value=store))
    dashboard = _make_state(tmp_path)
    for slot in ("p1", "p2"):
        dashboard.get_or_create_slot(slot)
    dashboard.get_or_create_slot("e1", memory_mode="incognito")
    dashboard.get_or_create_slot("t1", memory_mode="temporary")
    return dashboard


def _app(state, *, internal: bool = True) -> web.Application:
    from kiro_crew.dashboard.handlers import api_lessons_create

    @web.middleware
    async def internal_secret(request, handler):
        # What token_auth publishes for a caller that presented the internal secret.
        request["internal_auth"] = internal
        return await handler(request)

    app = web.Application(middlewares=[internal_secret])
    app["state"] = state
    app.router.add_post("/api/memory/rate", route.api_memory_rate)
    app.router.add_post("/api/lessons", api_lessons_create)
    return app


async def _post(state, session: str, body: dict, *, internal: bool = True):
    async with TestClient(TestServer(_app(state, internal=internal))) as client:
        resp = await client.post("/api/memory/rate", json=body, headers={"X-Session-Key": session})
        return resp.status, await resp.json()


async def _lesson(state, session: str):
    async with TestClient(TestServer(_app(state))) as client:
        resp = await client.post(
            "/api/lessons",
            json={"rule": "remember this", "category": "knowledge"},
            headers={"X-Session-Key": session},
        )
        return resp.status, await resp.json()


def _scores(tier) -> list[tuple]:
    result = tier.recall("project db postgres", cap=3000)
    return [
        (row.get("id"), row.get("score"))
        for group in ("facts", "episodes")
        for row in (result.get("retrieval") or {}).get(group) or ()
    ]


def _nothing_stored(tier) -> bool:
    with tier._db_lock:
        return not mv._exists(tier.db)


_RATE = {"id": "[memory:key:project.db]", "verdict": "helped"}


# ---- the P1 row, by name ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_rating_through_the_route_writes_one_row(state, store):
    assert await _post(state, "dashboard:p1", _RATE) == (200, {"outcome": "rated"})
    assert list(mv.read(store, ["key:project.db"])) == ["key:project.db"]


@pytest.mark.asyncio
async def test_a_second_rating_the_same_day_from_another_session_writes_nothing(state, store):
    assert (await _post(state, "dashboard:p1", _RATE))[1] == {"outcome": "rated"}
    before = mv.read(store, ["key:project.db"])
    assert (await _post(state, "dashboard:p2", _RATE))[1] == {"outcome": "already rated today"}
    assert mv.read(store, ["key:project.db"]) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "switch", ["memory.writes_enabled", "memory.persistence_enabled"], ids=["writes", "persistence"]
)
async def test_refused_when_memory_writes_are_off_in_config(state, store, monkeypatch, switch):
    memory = SimpleNamespace(persistence_enabled=True, writes_enabled=True)
    setattr(memory, switch.split(".")[1], False)
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        lambda *a, **k: SimpleNamespace(memory=memory),
    )
    scores = _scores(store)
    status, body = await _post(state, "dashboard:p1", _RATE)
    lesson_status, lesson = await _lesson(state, "dashboard:p1")
    # The lessons route's refusal: same status, same code, the same switch named.
    assert (status, body["code"]) == (lesson_status, lesson["code"]) == (403, body["code"])
    assert body["code"] in ("writes_disabled", "persistence_disabled")
    assert f"({switch} is false)" in body["error"] and f"({switch} is false)" in lesson["error"]
    assert _nothing_stored(store) and _scores(store) == scores


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "session", ["dashboard:e1", "dashboard:t1"], ids=["incognito", "temporary"]
)
async def test_refused_in_an_incognito_or_temporary_session(state, store, session):
    scores = _scores(store)
    status, body = await _post(state, session, _RATE)
    lesson_status, lesson = await _lesson(state, session)
    # The lessons route's refusal: same status, same sentence.
    assert (status, body["error"]) == (lesson_status, lesson["error"])
    assert status == 403 and body["code"] == "restricted_session"
    assert "not allowed in this session mode" in body["error"]
    assert _nothing_stored(store) and _scores(store) == scores


def test_refused_when_capabilities_memory_writes_is_off(store, monkeypatch):
    _install(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "capabilities": {"memory_writes": {"enabled": False}},
        }
    )
    posted: list = []
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda *_a, **_k: ("cli_chat", ""))
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda *_a, **_k: "cli_chat")
    monkeypatch.setattr(mcp_core, "_post", lambda *a, **k: posted.append(a) or {"outcome": "rated"})
    scores = _scores(store)
    refusal = learn.memory_rate("memory_rate", dict(_RATE))
    # learn_add's own refusal, word for word, and nothing was sent to the gateway.
    assert refusal == learn.learn_add("learn_add", {"rule": "remember this"})
    assert refusal == "Error: durable memory writes blocked by governance policy"
    assert posted == []
    assert _nothing_stored(store) and _scores(store) == scores


@pytest.mark.asyncio
async def test_refused_when_the_agents_task_profile_denies_memory_writes(state, store, monkeypatch):
    denied = web.json_response(
        {"error": "durable memory writes blocked by governance policy", "code": "policy_denied"},
        status=403,
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.cron._agent_memory_writes_refusal",
        AsyncMock(return_value=denied),
    )
    status, body = await _post(state, "dashboard:p1", _RATE)
    assert (status, body["code"]) == (403, "policy_denied")
    assert _nothing_stored(store)


# ---- the route's own boundary ------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"id": "key:project.db", "verdict": "useless"}, "verdict_invalid"),
        ({"id": "", "verdict": "helped"}, "id_invalid"),
        ({"id": "x" * 601, "verdict": "helped"}, "id_invalid"),
        (
            {"id": "key:project.db", "verdict": "helped", "replaced_by": "key:a"},
            "replaced_by_invalid",
        ),
        ({"id": "key:project.db", "verdict": "wrong", "replaced_by": 7}, "replaced_by_invalid"),
    ],
)
async def test_a_malformed_rating_is_refused_before_any_write(state, store, body, code):
    status, answer = await _post(state, "dashboard:p1", body)
    assert (status, answer["code"]) == (400, code)
    assert _nothing_stored(store)


@pytest.mark.asyncio
async def test_only_an_agent_with_the_internal_secret_rates(state, store):
    assert (await _post(state, "dashboard:p1", _RATE, internal=False))[0] == 403
    status, body = await _post(state, "dashboard:ui", _RATE)
    assert (status, body["code"]) == (403, "agent_only")
    assert _nothing_stored(store)


@pytest.mark.asyncio
async def test_a_made_up_id_through_the_route_writes_nothing(state, store):
    body = {"id": "key:project.nope", "verdict": "wrong", "replaced_by": "key:project.db"}
    assert await _post(state, "dashboard:p1", body) == (200, {"outcome": "no such memory"})
    assert _nothing_stored(store)


@pytest.mark.asyncio
async def test_a_busy_store_answers_busy_and_writes_nothing(state, store, monkeypatch):
    from kiro_crew._sqlite_compat import sqlite3

    def locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(mv, "rate", locked)
    status, body = await _post(state, "dashboard:p1", _RATE)
    assert (status, body["code"]) == (503, "store_busy")
    assert _nothing_stored(store)


def _recall_request():
    request = MagicMock()
    request.path = "/api/memory/recall"
    flags = {"internal_auth": True}
    request.get = lambda key, default=None: flags.get(key, default)
    request.query = {"q": "project db postgres"}
    request.headers = {"X-Session-Key": "dashboard:p1"}
    request.app["state"]._owner_ws_clients = set()
    return request


@pytest.mark.asyncio
async def test_a_recall_line_carries_the_version_memory_rate_takes(store, monkeypatch):
    import json
    import re

    from kiro_crew.dashboard.handlers import memory_member as mm

    monkeypatch.setattr(mm, "_recognize_session", AsyncMock(return_value=None))
    monkeypatch.setattr(mm, "_blocks_reads_session", lambda *_a, **_kw: False)
    monkeypatch.setattr(mm, "resolve_lesson_memory_store", AsyncMock(return_value=("", None)))
    monkeypatch.setattr(mm, "vector_memory_for_store", AsyncMock(return_value=store))
    monkeypatch.setattr(mm, "markdown_memory_for_store", AsyncMock(return_value=None))
    monkeypatch.setattr(mm, "requesting_slot_project", lambda *_a, **_kw: None)
    monkeypatch.setattr(mm, "resolve_session_memory_mode", AsyncMock(return_value="persistent"))
    response = await mm.api_memory_recall(_recall_request())
    assert response.status == 200, response.text
    context = json.loads(response.text)["semantic_context"]
    shown = re.search(r"\[memory:(key:project\.db@[0-9a-f]{4})\]", context)
    assert shown, context
    assert mv.rate(store, f"[memory:{shown.group(1)}]", "helped") == {"outcome": "rated"}


def test_a_mode_reply_head_carries_the_version(store):
    from kiro_crew import memory_recall_tools

    result = memory_recall_tools.run(store, "latest", "postgres", None, lambda text: text)
    with store._db_lock:
        version = mv.find(store, "key:project.db").shown
    assert f"[memory:key:project.db@{version}]" in result["context"]
    # The ids list stays bare: it is what the recall-use counter reads.
    assert "key:project.db" in result["ids"]


def test_the_route_is_strict_internal_and_registered():
    from kiro_crew.dashboard.route_access import ROUTES
    from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS

    assert "/api/memory/rate" in _STRICT_INTERNAL_API_PATHS
    assert ("POST", "/api/memory/rate") in ROUTES


# ---- the tool's reply --------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "reply"),
    [
        ({"outcome": "rated"}, "rated"),
        (
            {"outcome": "changed to wrong", "replaced_by": "rated"},
            "changed to wrong; replaced_by: rated",
        ),
        (
            {"outcome": "rated", "replaced_by": "no such memory"},
            "rated; replaced_by: no such memory",
        ),
        (
            {"error": "Memory writes are not allowed in this session mode."},
            "Error: Memory writes are not allowed in this session mode.",
        ),
        ({}, "Error: the gateway did not say what happened."),
    ],
)
def test_the_tool_answers_in_one_line(monkeypatch, answer, reply):
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda *_a, **_k: ("cli_chat", ""))
    monkeypatch.setattr(mcp_core, "_vet_memory_writes_governance", lambda *_a: None)
    sent: list = []
    monkeypatch.setattr(
        mcp_core, "_post", lambda path, body, **k: sent.append((path, body, k)) or answer
    )
    assert (
        learn.memory_rate(
            "memory_rate", {"id": "key:a", "verdict": "wrong", "replaced_by": "key:b"}
        )
        == reply
    )
    assert sent == [
        (
            "/api/memory/rate",
            {"id": "key:a", "verdict": "wrong", "replaced_by": "key:b"},
            {"session_key": "cli_chat"},
        )
    ]


# ---- the hint in the recall reply --------------------------------------------------


def _session(shown: bool) -> str:
    return next(k for k in (f"dashboard:s{i}" for i in range(100)) if mv.show_hint(k) is shown)


def _recall(monkeypatch, session: str, result: dict, args: dict) -> str:
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda *_a, **_k: (session, ""))
    monkeypatch.setattr(learn, "_timed_recall", lambda params, sk: (dict(result), 0.2))
    return learn.memory_recall("memory_recall", {"query": "postgres", **args})


_CREW_ROW = {"id": "key:project.db", "snippet": "project.db: postgres 13"}
_NOTEBOOK_ROW = {"id": "markdown:notes.md", "snippet": "notes"}
_PROVIDER_ROW = {"id": "mem0:42", "snippet": "x", "provider": "mem0"}


@pytest.mark.parametrize("shown", [True, False])
def test_an_auto_reply_with_a_crew_row_carries_the_hint_in_its_half(monkeypatch, shown):
    import json

    result = {"retrieval": {"facts": [_NOTEBOOK_ROW, _CREW_ROW], "episodes": []}}
    reply = json.loads(_recall(monkeypatch, _session(shown), result, {}))
    assert ("rate_hint" in reply) is shown
    if shown:
        assert reply["rate_hint"] == mv.RATE_HINT


def test_no_hint_where_governance_refuses_memory_writes(monkeypatch):
    from kiro_crew.mcp_core_parts import governance

    _install(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "capabilities": {"memory_writes": {"enabled": False}},
        }
    )
    audited: list = []
    monkeypatch.setattr(governance, "_audit_governance_deny", lambda *a, **k: audited.append(a))
    result = {"retrieval": {"facts": [_CREW_ROW], "episodes": []}}
    assert "rate_hint" not in _recall(monkeypatch, _session(True), result, {})
    mode = {"context": "rows", "ids": ["key:a"]}
    assert mv.RATE_HINT not in _recall(monkeypatch, _session(True), mode, {"mode": "latest"})
    # Leaving the hint out refuses nothing, so nothing is audited as refused.
    assert audited == []


@pytest.mark.parametrize(
    "rows", [[], [_NOTEBOOK_ROW], [_PROVIDER_ROW], [_NOTEBOOK_ROW, _PROVIDER_ROW]]
)
def test_an_auto_reply_with_no_rateable_row_carries_no_hint(monkeypatch, rows):
    result = {"retrieval": {"facts": rows, "episodes": []}, "lessons_context": "- a lesson"}
    assert "rate_hint" not in _recall(monkeypatch, _session(True), result, {})


@pytest.mark.parametrize(("ids", "shown"), [(["key:a"], True), ([], True), (["key:a"], False)])
def test_a_mode_reply_carries_the_hint_as_a_line_after_took(monkeypatch, ids, shown):
    result = {"context": "rows", "ids": ids}
    text = _recall(monkeypatch, _session(shown), result, {"mode": "latest"})
    expected = "rows\nTook 0.2 s." + (f"\n{mv.RATE_HINT}" if ids and shown else "")
    assert text == expected


@pytest.mark.parametrize("shown", [True, False])
def test_an_opened_memory_carries_the_hint_in_its_half(monkeypatch, shown):
    from kiro_crew.memory_recall_open_render import render_open

    answer = {"memory": {"id": "key:project.db", "text": "v"}}
    monkeypatch.setattr(
        mcp_core, "require_strict_session_key", lambda *_a, **_k: (_session(shown), "")
    )
    monkeypatch.setattr(learn, "_timed_recall", lambda params, sk: (answer, 0.2))
    text = learn.memory_recall("memory_recall", {"mode": "open", "id": "key:project.db"})
    expected = f"{render_open(answer)}\nTook 0.2 s." + (f"\n{mv.RATE_HINT}" if shown else "")
    assert text == expected
    monkeypatch.setattr(learn, "_timed_recall", lambda params, sk: ({"error": "busy"}, 0.2))
    assert mv.RATE_HINT not in learn.memory_recall("memory_recall", {"mode": "open", "id": "x"})


def test_an_opened_memory_shows_the_version_memory_rate_checks(store):
    import re

    from kiro_crew.memory_recall_open import find_record
    from kiro_crew.memory_recall_open_render import render_open

    record = find_record(store, "key:project.db", project_dir=None)
    text = render_open({"memory": {k: v for k, v in record.items() if k != "position"}})
    shown = re.search(r"\[memory:(key:project\.db@[0-9a-f]{4})\]", text)
    assert shown, text
    # Unchanged, the opened version is the one memory_rate computes: it is rated.
    assert mv.rate(store, shown.group(1), "helped") == {"outcome": mv.RATED}
    assert store.set_semantic("project.db", "postgres 16", 0.9, "user_explicit") is None
    assert mv.rate(store, shown.group(1), "wrong") == {"outcome": mv.STALE}


def test_open_takes_an_id_as_a_recall_line_prints_it(monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    sent: list[str] = []
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda *_a, **_k: ("s1", ""))
    monkeypatch.setattr(mcp_core, "_get", lambda path, **_k: sent.append(path) or {})
    learn.memory_recall("memory_recall", {"mode": "open", "id": "[memory:key:project.db@ab12]"})
    assert parse_qs(urlsplit(sent[0]).query)["id"] == ["key:project.db"]


def test_the_hint_costs_about_thirty_tokens():
    # The RFC's budget (section 6): about 30 tokens, at roughly 4 characters a token.
    assert len(mv.RATE_HINT) <= 140


@pytest.mark.parametrize(
    "reference",
    ["[memory:key:project.db@ab12]", "key:project.db@ab12", "[memory:key:project.db]"],
)
def test_exact_finds_a_reference_as_a_reply_prints_it(store, reference):
    from kiro_crew import memory_recall_tools

    result = memory_recall_tools.run(store, "exact", reference, None, lambda text: text)
    assert result["ids"] == ["key:project.db"], result["context"]


@pytest.mark.parametrize(
    ("query", "kept"),
    [
        ("mail key:bob@beef.io now", "beef.io"),
        ("see [memory:foo@cafe.com]", "cafe.com"),
        ("foo-key:x@ab12 here", "foo-key:x@ab12"),
    ],
)
def test_exact_keeps_text_that_is_not_a_reference(query, kept):
    from kiro_crew.memory_recall_tools import _VERSION_SUFFIX

    assert kept in _VERSION_SUFFIX.sub(r"\1", query)


def test_exact_strips_the_version_of_an_episode_reference():
    from kiro_crew.memory_recall_tools import _VERSION_SUFFIX

    uuid = "0b1c2d3e-4f50-6172-8394-a5b6c7d8e9f0"
    assert _VERSION_SUFFIX.sub(r"\1", f"[memory:{uuid}@ab12] and {uuid}@CD34.") == (
        f"[memory:{uuid}] and {uuid}."
    )


@pytest.mark.asyncio
async def test_the_first_accepted_rating_gives_a_store_its_version_key(
    tmp_path, monkeypatch, state
):
    import re

    from kiro_crew import memory_recall_tools
    from kiro_crew.dashboard.handlers import memory_member as mm

    path = tmp_path / "member-carol" / "memory.db"
    create_member_database(path, member_id="carol", store_id="member-carol")
    fresh = open_member_database(path, member_id="carol", store_id="member-carol")
    try:
        assert fresh.set_semantic("project.db", "postgres 13", 0.9, "user_explicit") is None
        monkeypatch.setattr(mm, "_recognize_session", AsyncMock(return_value=None))
        monkeypatch.setattr(mm, "_blocks_reads_session", lambda *_a, **_kw: False)
        monkeypatch.setattr(mm, "resolve_lesson_memory_store", AsyncMock(return_value=("", None)))
        monkeypatch.setattr(mm, "vector_memory_for_store", AsyncMock(return_value=fresh))
        monkeypatch.setattr(mm, "markdown_memory_for_store", AsyncMock(return_value=None))
        monkeypatch.setattr(mm, "requesting_slot_project", lambda *_a, **_kw: None)
        monkeypatch.setattr(mm, "resolve_session_memory_mode", AsyncMock(return_value="persistent"))
        monkeypatch.setattr(route, "vector_memory_for_store", AsyncMock(return_value=fresh))
        # A recall writes nothing: it shows the bare id, and the store stays keyless.
        response = await mm.api_memory_recall(_recall_request())
        assert response.status == 200, response.text
        context = json.loads(response.text)["semantic_context"]
        assert "[memory:key:project.db]" in context
        assert mv.key(fresh) is None
        # A rating the write gates refuse leaves no key either.
        status, _body = await _post(state, "dashboard:e1", _RATE)
        assert status == 403
        assert mv.key(fresh) is None
        # The first accepted rating makes the key; recall shows versions from then on.
        assert await _post(state, "dashboard:p1", _RATE) == (200, {"outcome": "rated"})
        assert mv.key(fresh) is not None
        result = memory_recall_tools.run(fresh, "latest", "postgres", None, lambda text: text)
        assert re.search(r"\[memory:key:project\.db@[0-9a-f]{4}\]", result["context"])
    finally:
        fresh.close()

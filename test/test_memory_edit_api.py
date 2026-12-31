"""Bulk routes cross the production owner and store resolution gates."""

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from member_memory_helpers import env as _member_env
from member_memory_helpers import request

from kiro_crew import memory_schema
from kiro_crew.dashboard.handlers import memory_edit
from kiro_crew.vector_memory import LessonWriteOutcome, _lesson_key
from kiro_crew.vector_memory_runtime.lessons import _LESSON_NEGATIVE_SEP

env = _member_env


@pytest.mark.asyncio
@pytest.mark.parametrize("internal", [False, True])
async def test_agent_and_nonowner_cannot_reach_bulk_even_without_store(env, internal):
    for handler in (
        memory_edit.api_memory_records,
        memory_edit.api_memory_records_refresh,
        memory_edit.api_memory_bulk_preview,
        memory_edit.api_memory_bulk_apply,
    ):
        response = await handler(
            request(
                env,
                body={} if handler != memory_edit.api_memory_records else None,
                internal=internal,
            )
        )
        assert response.status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_owner_bulk_selects_only_requested_store_and_is_retryable(env, name):
    for tier in env.tiers.values():
        assert tier.set_semantic("user.email", "owner@old.example", 1.0, "user_explicit") is None
    for key in ("default", "member-alice", "member-bob"):
        response = await memory_edit.api_memory_records(
            request(env, query={"store": key, "q": "email"}, owner=True)
        )
        assert response.status == 200
        assert json.loads(response.text)["total"] == 1
    response = await memory_edit.api_memory_bulk_preview(
        request(
            env,
            owner=True,
            session="dashboard:ui",
            body={
                "store": name,
                "selection": {"query": {"q": "email"}},
                "operation": {"type": "replace_text", "find": "old", "replacement": "new"},
            },
        )
    )
    assert response.status == 200, response.text
    preview = json.loads(response.text)
    for _ in range(2):
        response = await memory_edit.api_memory_bulk_apply(
            request(
                env,
                owner=True,
                session="dashboard:ui",
                body={"store": name, "preview_id": preview["preview_id"]},
            )
        )
        assert response.status == 200, response.text
        assert json.loads(response.text)["changed_count"] == 1
    for key, tier in env.tiers.items():
        expected = "new" if key == ("" if name == "default" else name) else "old"
        assert (
            json.loads(tier.get_semantic("user.email")["value_json"]) == f"owner@{expected}.example"
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_owner_record_listing_accepts_query_auth_token_without_widening_filters(env, name):
    tier = env.tiers["" if name == "default" else name]
    tier.set_semantic("user.contact", "selected contact", 1.0, "user_explicit")
    tier.set_semantic("user.language", "unrelated language", 1.0, "user_explicit")
    query = {"store": name, "q": "contact", "kind": "fact", "token": "fixture-link-token"}
    response = await memory_edit.api_memory_records(request(env, query=query, owner=True))
    assert response.status == 200, response.text
    payload = json.loads(response.text)
    assert payload["total"] == 1
    assert [entry["id"] for entry in payload["entries"]] == ["user.contact"]
    assert "fixture-link-token" not in response.text

    query["topic"] = "contact"
    invalid = await memory_edit.api_memory_records(request(env, query=query, owner=True))
    assert invalid.status == 400
    denied = await memory_edit.api_memory_records(request(env, query=query))
    assert denied.status == 403


@pytest.mark.asyncio
async def test_bad_store_and_invalid_filters_fail_explicitly(env):
    for query, status in [
        ({"store": "unknown"}, 404),
        ({"store": "default", "kind": "typo"}, 400),
        ({"store": "default", "limit": "-1"}, 400),
        ({"store": "default", "topic": "typo"}, 400),
        ({"store": "default", "topic": "email"}, 400),
    ]:
        response = await memory_edit.api_memory_records(request(env, query=query, owner=True))
        assert response.status == status


@pytest.mark.asyncio
@pytest.mark.parametrize("filters", [7, True, "box", None])
async def test_bulk_preview_filters_of_the_wrong_type_answer_400(env, filters):
    response = await memory_edit.api_memory_bulk_preview(
        request(
            env,
            owner=True,
            session="dashboard:ui",
            body={
                "store": "default",
                "selection": {"query": {"q": "email", "meaning": True, "filters": filters}},
                "operation": {"type": "replace_text", "find": "old", "replacement": "new"},
            },
        )
    )
    assert response.status == 400, response.text
    assert json.loads(response.text)["error"] == "Invalid memory filter."


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_http_query_refresh_counts_current_membership_and_inactive_exclusions(env, name):
    tier = env.tiers["" if name == "default" else name]

    def seed():
        for candidate in env.tiers.values():
            for index in range(4):
                assert (
                    candidate.set_semantic(
                        f"user.contact{index}", "Straße user@example.org", 1.0, "user_explicit"
                    )
                    is None
                )

    await asyncio.to_thread(seed)

    @web.middleware
    async def owner_principal(request, handler):
        # Authentication is a fixture principal; the actual owner/store gates,
        # bounded JSON reader and selection service all run over HTTP below.
        request["user"] = "owner"
        request["app"] = ""
        return await handler(request)

    app = web.Application(middlewares=[owner_principal])
    app["state"] = env.state
    app.router.add_post("/api/memory/records/refresh", memory_edit.api_memory_records_refresh)
    selected = {
        "query": {"q": "STRASSE", "kind": "fact"},
        "exclude": [
            {"kind": "fact", "id": "user.contact0"},
            {"kind": "fact", "id": "user.contact1"},
        ],
    }
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/memory/records/refresh", json={"store": name, "selection": selected}
        )
        assert response.status == 200, await response.text()
        assert await response.json() == {"matched_count": 2}

        def change_membership():
            tier.delete_semantic("user.contact0", source="user_explicit")
            tier.set_semantic("user.contact1", "No matching phrase", 1.0, "user_explicit")
            tier.set_semantic(
                "user.contact4", "Ｓｔｒａｓｓｅ user@example.org", 1.0, "user_explicit"
            )

        await asyncio.to_thread(change_membership)
        before = {key: candidate.db.total_changes for key, candidate in env.tiers.items()}
        response = await client.post(
            "/api/memory/records/refresh", json={"store": name, "selection": selected}
        )
        assert response.status == 200, await response.text()
        assert await response.json() == {"matched_count": 3}
        for peer in {"default", "member-alice", "member-bob"} - {name}:
            response = await client.post(
                "/api/memory/records/refresh", json={"store": peer, "selection": selected}
            )
            assert response.status == 200, await response.text()
            assert await response.json() == {"matched_count": 2}
        response = await client.post(
            "/api/memory/records/refresh",
            json={"store": name, "items": selected["exclude"]},
        )
        explicit = await response.json()
        assert response.status == 200
        assert set(explicit) == {"entries", "missing"}
        assert [row["id"] for row in explicit["entries"]] == ["user.contact1"]
        assert explicit["missing"] == [{"kind": "fact", "id": "user.contact0"}]
        assert {key: candidate.db.total_changes for key, candidate in env.tiers.items()} == before


@pytest.mark.asyncio
async def test_private_store_unavailable_never_returns_global_records(env, monkeypatch):
    async def unavailable(state, name):
        return None

    monkeypatch.setattr(memory_edit, "vector_memory_for_store", unavailable)
    response = await memory_edit.api_memory_records(
        request(env, query={"store": "member-alice"}, owner=True)
    )
    assert response.status == 503
    assert json.loads(response.text)["code"] == "store_unavailable"


@pytest.mark.asyncio
async def test_record_listing_sorts_filters_and_counts_facets(env):
    tier = env.tiers[""]
    tier.set_semantic("user.a", "first", 0.9, "user_explicit")
    tier.set_semantic("user.b", "second", 1.0, "taskrunner")
    query = {
        "store": "default",
        "sort": "confidence",
        "order": "asc",
        "facets": "1",
        "source": "user_explicit",
    }
    response = await memory_edit.api_memory_records(request(env, query=query, owner=True))
    assert response.status == 200, response.text
    payload = json.loads(response.text)
    assert [entry["id"] for entry in payload["entries"]] == ["user.a"]
    assert payload["facets"]["source"] == {"user_explicit": 1, "taskrunner": 1}
    for bad in ({"order": "up"}, {"facets": "yes"}, {"sort": "size"}, {"conf_min": "x"}):
        refused = await memory_edit.api_memory_records(
            request(env, query={"store": "default", **bad}, owner=True)
        )
        assert refused.status == 400


@pytest.mark.asyncio
async def test_a_facet_value_holding_a_credential_is_not_returned(env):
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    value = {"rule": "Use the CI token", "category": "tool", "applies": "always"}
    env.tiers[""].set_semantic("lesson.leak", {**value, "repo_scope": secret}, 1.0, "user_explicit")
    env.tiers[""].set_semantic(
        "lesson.ok", {**value, "repo_scope": "website"}, 1.0, "user_explicit"
    )
    query = {"store": "default", "facets": "1"}
    response = await memory_edit.api_memory_records(request(env, query=query, owner=True))
    assert response.status == 200, response.text
    assert secret not in response.text
    assert json.loads(response.text)["facets"]["scope"] == {"website": 1}


@pytest.mark.asyncio
async def test_record_listing_by_meaning_validates_its_mode_and_needs_a_model(env):
    tier = env.tiers[""]
    tier.embed_fn = None
    tier.embed_fn_factory = None
    tier.set_semantic("user.a", "first", 0.9, "user_explicit")
    for bad in ({"mode": "fuzzy", "q": "x"}, {"weak": "yes", "q": "x"}, {"mode": "meaning"}):
        refused = await memory_edit.api_memory_records(
            request(env, query={"store": "default", **bad}, owner=True)
        )
        assert refused.status == 400
    no_model = await memory_edit.api_memory_records(
        request(env, query={"store": "default", "mode": "meaning", "q": "first"}, owner=True)
    )
    assert no_model.status == 409
    assert json.loads(no_model.text)["code"] == "meaning_unavailable"


def _removed_with_a_proposal(
    tier, proposed: object = "Seattle", *, stored: object = "Seattle"
) -> int:
    """The owner removed this fact; an automated write then proposed bringing it back.

    Returns the proposal's id.
    """
    assert tier.set_semantic("user.city", stored, 1.0, "user_explicit") is None
    assert tier.delete_semantic("user.city", "user_explicit")
    assert tier.set_semantic("user.city", proposed, 0.9, "consolidation") is not None
    assert tier.get_semantic("user.city") is None
    return tier.db.execute(
        "SELECT id FROM memory_revisions WHERE record_id = 'key:user.city' AND status = 'conflict'"
    ).fetchone()[0]


async def _city_rows(env, name, **query) -> list:
    response = await memory_edit.api_memory_records(
        request(env, query={"store": name, "q": "city", **query}, owner=True)
    )
    assert response.status == 200, response.text
    return json.loads(response.text)["entries"]


async def _review(env, name, row, operation) -> dict:
    """Preview and apply *operation* on *row* through the owner's bulk routes."""
    selection = {"items": [{key: row[key] for key in ("kind", "id", "revision")}]}
    body = {"store": name, "selection": selection, "operation": operation}
    response = await memory_edit.api_memory_bulk_preview(
        request(env, owner=True, session="dashboard:ui", body=body)
    )
    assert response.status == 200, response.text
    preview = json.loads(response.text)
    response = await memory_edit.api_memory_bulk_apply(
        request(
            env,
            owner=True,
            session="dashboard:ui",
            body={"store": name, "preview_id": preview["preview_id"]},
        )
    )
    assert response.status == 200, response.text
    return preview


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_keep_current_closes_the_proposal_on_a_removed_record_and_it_stays_removed(env, name):
    tier = env.tiers["" if name == "default" else name]
    _removed_with_a_proposal(tier)
    for listing in ({}, {"facets": "1"}):
        rows = await _city_rows(env, name, **listing)
        assert len(rows) == 1
        assert rows[0]["removed"] is True
        assert rows[0]["metadata"]["pending_conflicts"] == 1
    refreshed = await memory_edit.api_memory_records_refresh(
        request(
            env, owner=True, body={"store": name, "items": [{"kind": "fact", "id": "user.city"}]}
        )
    )
    assert json.loads(refreshed.text)["missing"] == []

    preview = await _review(env, name, rows[0], {"type": "set", "value": "Seattle"})

    assert preview["entries"][0]["operation"] == "resolve"
    assert tier.get_semantic("user.city") is None
    assert await _city_rows(env, name) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_keep_current_on_a_removed_record_whose_shown_source_ref_is_redacted(env, name):
    from kiro_crew.testing.synthetic_credentials import github_classic

    tier = env.tiers["" if name == "default" else name]
    stored = {"value": "Seattle", "source_ref": github_classic()}
    _removed_with_a_proposal(tier, "Tacoma", stored=stored)
    raw = "SELECT value_json, is_deleted FROM semantic_memory WHERE key = 'user.city'"
    kept = tuple(tier.db.execute(raw).fetchone())
    rows = await _city_rows(env, name)
    assert len(rows) == 1
    shown = json.loads(rows[0]["value_json"])
    assert shown["source_ref"] != stored["source_ref"]

    preview = await _review(env, name, rows[0], {"type": "set", "value": shown})

    assert preview["entries"][0]["operation"] == "resolve"
    assert tuple(tier.db.execute(raw).fetchone()) == kept
    assert await _city_rows(env, name) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_the_owner_list_counts_its_removed_rows_on_every_page(env, name):
    tier = env.tiers["" if name == "default" else name]
    _removed_with_a_proposal(tier)
    assert tier.set_semantic("user.city_area", "Downtown", 1.0, "user_explicit") is None
    for listing in ({}, {"sort": "updated"}, {"facets": "1"}):
        held = []
        for offset in ("0", "1"):
            query = {"store": name, "q": "city", "limit": "1", "offset": offset, **listing}
            response = await memory_edit.api_memory_records(request(env, query=query, owner=True))
            assert response.status == 200, response.text
            body = json.loads(response.text)
            assert (body["total"], body["removed"]) == (2, 1), listing
            held += [row.get("removed", False) for row in body["entries"]]
        # One of the two pages lists the removed row only in the count.
        assert sorted(held) == [False, True], listing


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_using_the_proposal_on_a_removed_record_restores_it_as_an_owner_write(env, name):
    tier = env.tiers["" if name == "default" else name]
    proposal = _removed_with_a_proposal(tier, "Tacoma")
    rows = await _city_rows(env, name)
    assert len(rows) == 1
    # A bulk forget counts the removed record and leaves it as it is.
    preview = await _review(env, name, rows[0], {"type": "forget"})
    assert (preview["matched_count"], preview["changed_count"]) == (1, 0)

    preview = await _review(env, name, rows[0], {"type": "restore", "revision_id": proposal})

    assert preview["entries"][0]["operation"] == "restore"
    restored = tier.get_semantic("user.city")
    assert json.loads(restored["value_json"]) == "Tacoma"
    assert restored["source"] == "user_explicit"
    rows = await _city_rows(env, name)
    assert [("removed" in row, row["metadata"]["pending_conflicts"]) for row in rows] == [
        (False, 0)
    ]


@pytest.mark.asyncio
async def test_bringing_back_a_removed_record_drops_the_attribution_it_was_forgotten_with(env):
    """As a save over a forgotten row does (``memory_schema._SEMANTIC_UPSERT_CREW``)."""
    tier = env.tiers["member-alice"]
    assert tier._lineage == memory_schema.LINEAGE_CREW
    facets = memory_schema.MemoryFacets(scope="a", surface="a", crew="a", session_key="a")
    assert tier.set_semantic("user.city", "Seattle", 1.0, "user_explicit", facets=facets) is None
    proposal = _removed_with_a_proposal(tier)
    tier.db.execute("UPDATE memory_items SET derived_from = 'a' WHERE key = 'user.city'")
    tier.db.commit()
    attribution = (
        "SELECT is_deleted, scope, surface, crew, session_key, derived_from "
        "FROM memory_items WHERE key = 'user.city'"
    )
    assert tuple(tier.db.execute(attribution).fetchone()) == (1, "a", "a", "a", "a", "a")
    rows = await _city_rows(env, "member-alice")
    assert len(rows) == 1

    await _review(env, "member-alice", rows[0], {"type": "restore", "revision_id": proposal})

    assert tuple(tier.db.execute(attribution).fetchone()) == (0, "", "", "", "", "")


async def _preview(env, name, row, operation):
    selection = {"items": [{key: row[key] for key in ("kind", "id", "revision")}]}
    body = {"store": name, "selection": selection, "operation": operation}
    return await memory_edit.api_memory_bulk_preview(
        request(env, owner=True, session="dashboard:ui", body=body)
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_a_proposal_filed_after_a_removed_record_was_previewed_makes_its_restore_stale(
    env, name
):
    tier = env.tiers["" if name == "default" else name]
    proposal = _removed_with_a_proposal(tier)
    rows = await _city_rows(env, name)
    assert len(rows) == 1
    response = await _preview(env, name, rows[0], {"type": "restore", "revision_id": proposal})
    assert response.status == 200, response.text
    # A second automated write files another proposal before the owner applies.
    assert tier.set_semantic("user.city", "Tacoma", 0.9, "consolidation") is not None

    applied = await memory_edit.api_memory_bulk_apply(
        request(
            env,
            owner=True,
            session="dashboard:ui",
            body={"store": name, "preview_id": json.loads(response.text)["preview_id"]},
        )
    )

    assert applied.status == 409, applied.text
    assert tier.get_semantic("user.city") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_a_removed_records_preview_reports_every_proposal_it_closes(env, name):
    tier = env.tiers["" if name == "default" else name]
    _removed_with_a_proposal(tier)
    rows = await _city_rows(env, name)
    assert len(rows) == 1
    assert rows[0]["metadata"]["pending_conflicts"] == 1
    # A second automated write files another proposal after the list was read.
    assert tier.set_semantic("user.city", "Tacoma", 0.9, "consolidation") is not None

    response = await _preview(env, name, rows[0], {"type": "set", "value": "Seattle"})

    assert response.status == 200, response.text
    entry = json.loads(response.text)["entries"][0]
    assert entry["operation"] == "resolve"
    assert entry["before"]["metadata"]["pending_conflicts"] == 2


@pytest.mark.asyncio
async def test_a_removed_fact_whose_identity_another_record_now_holds_is_refused_at_preview(env):
    tier = env.tiers[""]
    identity = {"subject": "user", "predicate": "home_city"}
    assert (
        tier.set_semantic("user.city", "Seattle", 1.0, "user_explicit", metadata=identity) is None
    )
    assert tier.delete_semantic("user.city", "user_explicit")
    assert tier.set_semantic("user.town", "Tacoma", 1.0, "user_explicit", metadata=identity) is None
    assert tier.set_semantic("user.city", "Seattle", 0.9, "consolidation") is not None
    proposal = tier.db.execute(
        "SELECT id FROM memory_revisions WHERE record_id = 'key:user.city' AND status = 'conflict'"
    ).fetchone()[0]
    rows = [row for row in await _city_rows(env, "default") if row["id"] == "user.city"]
    assert len(rows) == 1

    response = await _preview(env, "default", rows[0], {"type": "restore", "revision_id": proposal})

    assert response.status == 409, response.text
    assert "memory_identity_taken" in response.text
    assert tier.get_semantic("user.city") is None


def _removed_lesson_with_a_proposal(
    tier, lesson: object, proposed: object, *, key: str = "lesson.city_smoke", **kwargs
) -> int:
    assert tier.set_semantic(key, lesson, 1.0, "user_explicit", **kwargs) is None
    assert tier.delete_semantic(key, "user_explicit")
    assert tier.set_semantic(key, proposed, 0.9, "consolidation") is not None
    return tier.db.execute(
        "SELECT id FROM memory_revisions WHERE record_id = ? AND status = 'conflict'",
        (f"key:{key}",),
    ).fetchone()[0]


_CITY_RULE = "Run the city smoke test before a release"
_STANDING_CITY_LESSON = {
    "rule": _CITY_RULE,
    "category": "tool",
    "applies": "always",
    "negative": "Skipping it for a small change",
    "written_by": {"id": "p_owner", "kind": "human", "name": "The owner"},
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "proposed"),
    [
        pytest.param(
            _STANDING_CITY_LESSON,
            {
                **_STANDING_CITY_LESSON,
                "applies": "on_topic",
                "negative": None,
                "written_by": {"id": "p_agent", "kind": "agent", "name": "An agent"},
            },
            id="standing-mapping",
        ),
        pytest.param(
            f"{_CITY_RULE}{_LESSON_NEGATIVE_SEP}Skipping it for a docs-only change",
            None,
            id="legacy-in-band-clause",
        ),
        pytest.param(_CITY_RULE, None, id="legacy-plain-text"),
        pytest.param(
            {"rule": _CITY_RULE, "category": "tool"},
            {"rule": None, "category": "tool"},
            id="proposal-without-rule",
        ),
    ],
)
async def test_bring_back_returns_a_removed_lesson_exactly_as_stored(env, stored, proposed):
    """A re-add reaches a lesson's tombstone through its rule's key; Bring back keeps the rest.

    With no *proposed*, the re-add is an agent's ``write_lesson`` of the bare rule.
    """
    tier = env.tiers[""]
    key = _lesson_key(_CITY_RULE)
    if proposed is None:
        assert tier.set_semantic(key, stored, 1.0, "user_explicit") is None
        assert tier.delete_semantic(key, "user_explicit")
        result = tier.write_lesson(_CITY_RULE, source="consolidation", applies="on_topic")
        assert (result.outcome, result.reason) == (LessonWriteOutcome.REFUSED, "conflict_skip")
        assert result.proposal_restores is True
        proposal = result.proposal_id
    else:
        proposal = _removed_lesson_with_a_proposal(tier, stored, proposed, key=key)
    assert tier.get_semantic(key) is None
    rows = await _city_rows(env, "default")
    assert [(row["id"], row.get("removed")) for row in rows] == [(key, True)]

    preview = await _review(env, "default", rows[0], {"type": "restore", "revision_id": proposal})

    assert preview["entries"][0]["operation"] == "restore"
    assert json.loads(preview["entries"][0]["after"]["value_json"]) == stored
    restored = tier.get_semantic(key)
    assert restored is not None
    assert json.loads(restored["value_json"]) == stored
    rows = await _city_rows(env, "default")
    assert [("removed" in row, row["metadata"]["pending_conflicts"]) for row in rows] == [
        (False, 0)
    ]


@pytest.mark.asyncio
async def test_a_removed_scoped_lesson_comes_back_on_its_repo_scope(env):
    """As ``write_lesson`` stamps it: the ``scope`` axis mirrors the lesson's ``repo_scope``."""
    tier = env.tiers["member-alice"]
    assert tier._lineage == memory_schema.LINEAGE_CREW
    lesson = {"rule": "Run the city smoke test before a release", "repo_scope": "acme/city"}
    facets = memory_schema.MemoryFacets(scope="acme/city", crew="a")
    proposal = _removed_lesson_with_a_proposal(
        tier,
        lesson,
        {**lesson, "rule": "Run the city smoke test before every release"},
        facets=facets,
    )
    axes = "SELECT is_deleted, scope, crew FROM memory_items WHERE key = 'lesson.city_smoke'"
    assert tuple(tier.db.execute(axes).fetchone()) == (1, "acme/city", "a")
    rows = await _city_rows(env, "member-alice")
    assert len(rows) == 1

    await _review(env, "member-alice", rows[0], {"type": "restore", "revision_id": proposal})

    assert tuple(tier.db.execute(axes).fetchone()) == (0, "acme/city", "")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_a_removed_record_comes_back_only_through_its_proposal(env, name):
    tier = env.tiers["" if name == "default" else name]
    _removed_with_a_proposal(tier, "Tacoma")
    earlier = tier.db.execute(
        "SELECT min(id) FROM memory_revisions WHERE record_id = 'key:user.city' "
        "AND status = 'accepted'"
    ).fetchone()[0]
    rows = await _city_rows(env, name)
    assert len(rows) == 1

    restore = await _preview(env, name, rows[0], {"type": "restore", "revision_id": earlier})
    other = await _preview(env, name, rows[0], {"type": "set", "value": "Portland"})

    assert restore.status == 404, restore.text
    assert "memory_revision_missing" in restore.text
    assert other.status == 409, other.text
    assert "memory_record_removed" in other.text
    assert tier.get_semantic("user.city") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "proposed",
    [
        pytest.param("Tacoma", id="plain-text"),
        pytest.param({"value": "Tacoma", "category": "home"}, id="another-category"),
    ],
)
async def test_a_removed_fact_whose_proposal_drops_or_changes_its_category_stays_removed(
    env, proposed
):
    tier = env.tiers[""]
    stored = {"value": "Seattle", "category": "location"}
    proposal = _removed_with_a_proposal(tier, proposed, stored=stored)
    rows = await _city_rows(env, "default")
    assert [(row["id"], row.get("removed")) for row in rows] == [("user.city", True)]

    response = await _preview(env, "default", rows[0], {"type": "restore", "revision_id": proposal})

    assert response.status == 400, response.text
    assert "Identity, scope and provenance cannot be changed" in response.text
    assert tier.get_semantic("user.city") is None
    rows = await _city_rows(env, "default")
    assert [row["metadata"]["pending_conflicts"] for row in rows] == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_keep_current_on_a_removed_number_closes_its_proposal_as_the_page_sends_it(env, name):
    """The page reads a value stored as ``14.0`` as 14, and Keep current sends that back."""
    tier = env.tiers["" if name == "default" else name]
    assert tier.set_semantic("user.city_districts", 14.0, 1.0, "user_explicit") is None
    assert tier.delete_semantic("user.city_districts", "user_explicit")
    assert tier.set_semantic("user.city_districts", 15, 0.9, "consolidation") is not None
    stored = "SELECT is_deleted, value_json FROM {} WHERE key = 'user.city_districts'".format(
        "memory_items" if tier._lineage == memory_schema.LINEAGE_CREW else "semantic_memory"
    )
    assert tuple(tier.db.execute(stored).fetchone()) == (1, "14.0")
    rows = await _city_rows(env, name)
    assert len(rows) == 1

    preview = await _review(env, name, rows[0], {"type": "set", "value": 14})

    assert preview["entries"][0]["operation"] == "resolve"
    assert tuple(tier.db.execute(stored).fetchone()) == (1, "14.0")
    assert await _city_rows(env, name) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["default", "member-alice"])
async def test_keep_current_on_a_live_number_with_a_redacted_source_ref_closes_its_proposal(
    env, name
):
    """The page sends a live ``14.0`` back as 14, beside the ``source_ref`` it was shown."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    tier = env.tiers["" if name == "default" else name]
    key = "user.city_districts"
    stored = {"value": 14.0, "source_ref": github_classic()}
    assert tier.set_semantic(key, stored, 1.0, "user_explicit") is None
    # The global store files no proposal on a live fact's value; both file an inferred forget.
    assert tier.propose_semantic_delete(key, "consolidation")
    raw = "SELECT value_json FROM {} WHERE key = ?".format(
        "memory_items" if tier._lineage == memory_schema.LINEAGE_CREW else "semantic_memory"
    )
    kept = tier.db.execute(raw, (key,)).fetchone()[0]
    assert type(json.loads(kept)["value"]) is float
    rows = await _city_rows(env, name)
    assert [row["metadata"]["pending_conflicts"] for row in rows] == [1]
    shown = json.loads(rows[0]["value_json"])
    assert shown["source_ref"] != stored["source_ref"]
    assert type(shown["value"]) is float

    sent = {**shown, "value": int(shown["value"])}
    preview = await _review(env, name, rows[0], {"type": "set", "value": sent})

    assert preview["entries"][0]["operation"] == "resolve"
    assert tier.db.execute(raw, (key,)).fetchone()[0] == kept
    rows = await _city_rows(env, name)
    assert [row["metadata"]["pending_conflicts"] for row in rows] == [0]

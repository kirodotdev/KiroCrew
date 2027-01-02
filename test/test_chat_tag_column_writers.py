"""Who may write the sidebar board (``/api/chat/tag-columns``).

The board is one shared layout with no owner, like the tag vocabulary, so every
column write applies ``_refuse_vocabulary_write``: an app caller and an admitted
crew member are refused, and so is a ``dashboard:`` key naming a slot that is
gone. The person (the browser) keeps full authority, and the create endpoint
draws on a per-caller budget an internal caller cannot outrun. Reads stay open.

A dashboard session that is neither the owner's nor a Shared Crew teammate's (a
messaging allow-list link) is refused every board write and every tag create,
rename and delete; an app token and a channel agent keep what they had.
"""

from __future__ import annotations

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state, _make_tags_app

from kiro_crew.dashboard import create_rate_limit
from kiro_crew.dashboard.token_auth import MEMBER_CHAT_PRINCIPAL_KEY

_TAG = {"id": "t00000000001", "name": "Active", "color": "#22c55e", "order": 0, "status": True}
_COLS = [
    {"id": "c1", "name": "One", "tag_ids": [], "mode": "any", "order": 0, "source": "tags"},
    {"id": "c2", "name": "Two", "tag_ids": [], "mode": "any", "order": 1, "source": "tags"},
]


@pytest.fixture(autouse=True)
def _hermetic_signing_secret(monkeypatch):
    from kiro_crew.dashboard import token_secret

    monkeypatch.setattr(token_secret, "_get_secret", lambda: b"test-signing-key")


def _board_app(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state._tags = [dict(_TAG)]
    state._tag_boards = [dict(c) for c in _COLS]
    app = _make_tags_app(state)

    @web.middleware
    async def _claims(request, handler):
        # Stands in for the token middleware (app claim) and the chat-route gate
        # (verified member principal).
        if request.headers.get("X-As-App"):
            request["app"] = request.headers["X-As-App"]
        if request.headers.get("X-As-Member"):
            request[MEMBER_CHAT_PRINCIPAL_KEY] = request.headers["X-As-Member"]
        return await handler(request)

    app.middlewares.append(_claims)
    return state, app


_WRITES = [
    ("post", "/api/chat/tag-columns", {"name": "Coined", "tag_ids": ["t00000000001"]}),
    ("patch", "/api/chat/tag-columns/c1", {"name": "Renamed"}),
    ("delete", "/api/chat/tag-columns/c1", None),
    ("put", "/api/chat/tag-columns/order", {"ids": ["c2", "c1"]}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body", _WRITES)
@pytest.mark.parametrize(
    "headers,code",
    [
        ({"X-As-App": "some-app"}, "app_forbidden"),
        ({"X-As-Member": "member:member-x-deadbeef"}, "app_forbidden"),
        ({"X-Session-Key": "dashboard:gone-slot"}, "caller_unattributable"),
    ],
)
async def test_no_agent_principal_writes_the_board(
    tmp_path, monkeypatch, method, path, body, headers, code
):
    """Mutation guard: drop the refusal from any one handler and its row goes 2xx."""
    state, app = _board_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        kwargs = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        resp = await getattr(client, method)(path, **kwargs)
        assert resp.status == 403
        assert (await resp.json())["code"] == code
    assert state._tag_boards == _COLS


@pytest.mark.asyncio
async def test_an_app_and_a_member_still_read_the_board(tmp_path, monkeypatch):
    _state, app = _board_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        for headers in ({"X-As-App": "some-app"}, {"X-As-Member": "member:member-x-deadbeef"}):
            resp = await client.get("/api/chat/tag-columns", headers=headers)
            assert resp.status == 200
            assert [c["id"] for c in await resp.json()] == ["c1", "c2"]


@pytest.mark.asyncio
async def test_the_person_keeps_every_write(tmp_path, monkeypatch):
    state, app = _board_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        created = await client.post(
            "/api/chat/tag-columns", json={"name": "Mine", "tag_ids": ["t00000000001"]}
        )
        assert created.status == 201
        assert (
            await client.put("/api/chat/tag-columns/order", json={"ids": ["c2", "c1"]})
        ).status == 200
        assert (await client.patch("/api/chat/tag-columns/c1", json={"name": "Uno"})).status == 200
        assert (await client.delete("/api/chat/tag-columns/c2")).status == 200
    assert [c["name"] for c in state._tag_boards] == ["Uno", "Mine"]


@pytest.mark.asyncio
async def test_a_repeated_id_in_a_reorder_leaves_no_two_columns_sharing_a_place(
    tmp_path, monkeypatch
):
    """A repeated id keeps its first place, so an unlisted column lands after it
    instead of sharing its ``order``; the request is still accepted."""
    state, app = _board_app(tmp_path, monkeypatch)
    state._tag_boards.append(
        {"id": "c3", "name": "Three", "tag_ids": [], "mode": "any", "order": 2, "source": "tags"}
    )
    async with TestClient(TestServer(app)) as client:
        resp = await client.put("/api/chat/tag-columns/order", json={"ids": ["c2", "c1", "c2"]})
        assert resp.status == 200
    orders = {c["id"]: c["order"] for c in state._tag_boards}
    assert orders == {"c2": 0, "c1": 1, "c3": 2}


@pytest.mark.asyncio
async def test_create_rate_limits_an_internal_caller(tmp_path, monkeypatch):
    """Mutation guard: drop the ``allow_create`` call and the whole burst is 201."""
    create_rate_limit.reset_for_tests()
    try:
        _state, app = _board_app(tmp_path, monkeypatch)
        headers = {"X-Internal-Secret": "s3cret", "X-Internal-Caller": "kirocrew-dashboard"}
        async with TestClient(TestServer(app)) as client:
            allowed = 0
            for i in range(create_rate_limit.MAX_TAG_COLUMN_CREATES_PER_WINDOW + 3):
                resp = await client.post(
                    "/api/chat/tag-columns",
                    json={"name": f"C{i}", "tag_ids": ["t00000000001"]},
                    headers=headers,
                )
                if resp.status == 201:
                    allowed += 1
                else:
                    assert resp.status == 429
                    assert (await resp.json())["code"] == "create_rate_limited"
        assert allowed == create_rate_limit.MAX_TAG_COLUMN_CREATES_PER_WINDOW
    finally:
        create_rate_limit.reset_for_tests()


@pytest.mark.asyncio
async def test_create_does_not_rate_limit_the_browser(tmp_path, monkeypatch):
    create_rate_limit.reset_for_tests()
    try:
        _state, app = _board_app(tmp_path, monkeypatch)
        async with TestClient(TestServer(app)) as client:
            for i in range(create_rate_limit.MAX_TAG_COLUMN_CREATES_PER_WINDOW + 3):
                resp = await client.post("/api/chat/tag-columns", json={"name": f"B{i}"})
                assert resp.status == 201
    finally:
        create_rate_limit.reset_for_tests()


@pytest.mark.asyncio
async def test_ensure_returns_the_existing_twin_under_the_lock(tmp_path, monkeypatch):
    """Two agents creating the same named column converge on one."""
    state, app = _board_app(tmp_path, monkeypatch)
    body = {"name": "Doing", "tag_ids": ["t00000000001"], "ensure": True}
    async with TestClient(TestServer(app)) as client:
        first = await client.post("/api/chat/tag-columns", json=body)
        assert first.status == 201
        again = await client.post("/api/chat/tag-columns", json={**body, "name": "doing"})
        assert again.status == 200
        assert (await again.json())["id"] == (await first.json())["id"]
    assert sum(1 for c in state._tag_boards if c.get("name") == "Doing") == 1
    assert all("ensure" not in c for c in state._tag_boards)


@pytest.mark.asyncio
async def test_without_ensure_create_still_appends(tmp_path, monkeypatch):
    """The board UI adds columns without ``ensure``; its behaviour is unchanged."""
    state, app = _board_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        for _ in range(2):
            resp = await client.post("/api/chat/tag-columns", json={"name": "", "tag_ids": []})
            assert resp.status == 201
    assert len(state._tag_boards) == len(_COLS) + 2


@pytest.mark.asyncio
async def test_reorder_with_a_stale_base_is_refused(tmp_path, monkeypatch):
    state, app = _board_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        stale = await client.put(
            "/api/chat/tag-columns/order", json={"ids": ["c2", "c1"], "base_ids": ["c2", "c1"]}
        )
        assert stale.status == 409
        assert (await stale.json())["code"] == "stale_base"
        assert [c["id"] for c in state._tag_boards] == ["c1", "c2"]
        fresh = await client.put(
            "/api/chat/tag-columns/order", json={"ids": ["c2", "c1"], "base_ids": ["c1", "c2"]}
        )
        assert fresh.status == 200
    assert [c["id"] for c in state._tag_boards] == ["c2", "c1"]


@pytest.mark.asyncio
async def test_an_agent_write_is_audited_as_the_agent_not_the_browser(tmp_path, monkeypatch):
    """SEL must tell an MCP-driven board change from the person clicking."""
    from unittest.mock import MagicMock

    from kiro_crew.dashboard import chat_tags

    create_rate_limit.reset_for_tests()
    audit = MagicMock()
    monkeypatch.setattr(chat_tags, "sel", lambda: audit)
    try:
        _state, app = _board_app(tmp_path, monkeypatch)
        headers = {"X-Internal-Secret": "s3cret", "X-Internal-Caller": "kirocrew-dashboard"}
        body = {"name": "Doing", "tag_ids": ["t00000000001"], "ensure": True}
        async with TestClient(TestServer(app)) as client:
            for _ in range(2):  # the second call is the ensure twin-hit
                resp = await client.post("/api/chat/tag-columns", json=body, headers=headers)
                assert resp.status in (200, 201)
            resp = await client.put(
                "/api/chat/tag-columns/order", json={"ids": ["c2", "c1"]}, headers=headers
            )
            assert resp.status == 200
    finally:
        create_rate_limit.reset_for_tests()
    rows = [c.kwargs for c in audit.log_api_access.call_args_list]
    assert len(rows) == 3
    assert all(r["source"] == "mcp" and r["caller"] == "kirocrew-dashboard" for r in rows), rows


@pytest.mark.asyncio
async def test_an_ensure_retry_does_not_spend_the_create_budget(tmp_path, monkeypatch):
    """Only an actual append is charged, so a retrying agent is not locked out."""
    create_rate_limit.reset_for_tests()
    try:
        _state, app = _board_app(tmp_path, monkeypatch)
        headers = {"X-Internal-Secret": "s3cret", "X-Internal-Caller": "kirocrew-dashboard"}
        body = {"name": "Doing", "tag_ids": ["t00000000001"], "ensure": True}
        async with TestClient(TestServer(app)) as client:
            for _ in range(create_rate_limit.MAX_TAG_COLUMN_CREATES_PER_WINDOW + 3):
                resp = await client.post("/api/chat/tag-columns", json=body, headers=headers)
                assert resp.status in (200, 201)
            fresh = await client.post(
                "/api/chat/tag-columns",
                json={"name": "Other", "tag_ids": ["t00000000001"]},
                headers=headers,
            )
            assert fresh.status == 201
    finally:
        create_rate_limit.reset_for_tests()


@pytest.mark.asyncio
async def test_ensure_does_not_match_a_column_that_also_shows_untagged(tmp_path, monkeypatch):
    state, app = _board_app(tmp_path, monkeypatch)
    state._tag_boards.append(
        {
            "id": "c3",
            "name": "Doing",
            "tag_ids": ["t00000000001"],
            "mode": "any",
            "order": 2,
            "source": "tags",
            "include_untagged": True,
        }
    )
    body = {"name": "Doing", "tag_ids": ["t00000000001"], "ensure": True}
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/tag-columns", json=body)
        assert resp.status == 201
        assert (await resp.json())["id"] != "c3"


@pytest.mark.asyncio
async def test_ensure_skips_a_hand_edited_column_with_non_list_tag_ids(tmp_path, monkeypatch):
    state, app = _board_app(tmp_path, monkeypatch)
    state._tag_boards.append(
        {"id": "c3", "name": "Doing", "tag_ids": 7, "mode": "any", "order": 2, "source": "tags"}
    )
    body = {"name": "Doing", "tag_ids": ["t00000000001"], "ensure": True}
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/tag-columns", json=body)
        assert resp.status == 201


# ── A dashboard session that is not the owner's ────────────────────────────

_OWNER = "U0OWNER"
#: The subject a messaging allow-list link puts in the dashboard session it mints.
_NON_OWNER = "U0NONOWNER"
_TEAMMATE = "U0TEAMMATE"
_INTERNAL = {"X-Internal-Secret": "s3cret", "X-Internal-Caller": "kirocrew-dashboard"}


def _owned_app(tmp_path, monkeypatch):
    """The tag routes behind a stand-in for token auth's claims, with an owner set.

    ``X-As-User`` is a dashboard session (app claim ``""``) for that subject;
    ``X-As-App`` an app token; neither leaves the claim absent, as token auth
    does for an internal caller acting as the person.
    """
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.owner_id = _OWNER
    state._tags = [dict(_TAG)]
    state._tag_boards = [dict(c) for c in _COLS]
    app = _make_tags_app(state, authenticate_owner=False)

    @web.middleware
    async def _claims(request, handler):
        if request.headers.get("X-As-User"):
            request["user"] = request.headers["X-As-User"]
            request["app"] = ""
        if request.headers.get("X-As-App"):
            request["user"] = request.headers["X-As-App"]
            request["app"] = request.headers["X-As-App"]
        return await handler(request)

    app.middlewares.insert(0, _claims)
    monkeypatch.setattr(
        "kiro_crew.shared_crew.teammate_access.is_shared_crew_teammate",
        lambda request: request.get("user") == _TEAMMATE,
    )
    return state, app


_VOCABULARY_WRITES = [
    ("post", "/api/chat/tags", {"name": "Coined"}),
    ("patch", "/api/chat/tags/t00000000001", {"name": "Renamed"}),
    ("delete", "/api/chat/tags/t00000000001", None),
    *_WRITES,
]


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body", _VOCABULARY_WRITES)
async def test_a_non_owner_dashboard_session_writes_no_tag_or_column(
    tmp_path, monkeypatch, method, path, body
):
    """Mutation guard: drop the owner check and create, rename, delete or a column write
    answers this session 2xx."""
    from unittest.mock import MagicMock

    from kiro_crew.dashboard import chat_tags

    audit = MagicMock()
    monkeypatch.setattr(chat_tags, "sel", lambda: audit)
    state, app = _owned_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        kwargs = {"headers": {"X-As-User": _NON_OWNER}}
        if body is not None:
            kwargs["json"] = body
        resp = await getattr(client, method)(path, **kwargs)
        assert resp.status == 403
        assert (await resp.json())["code"] == "owner_only"
    assert state._tags == [_TAG]
    assert state._tag_boards == _COLS
    row = audit.log_api_access.call_args.kwargs
    assert (row["caller"], row["outcome"], row["resources"]) == (
        _NON_OWNER,
        "denied",
        "non_owner_block",
    )


@pytest.mark.asyncio
async def test_a_non_owner_delete_keeps_the_tag_grant(tmp_path, monkeypatch):
    from kiro_crew.dashboard import chat_tag_grants

    state, app = _owned_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        made = await client.post(
            "/api/chat/tags", json={"name": "Owned"}, headers={"X-As-User": _OWNER}
        )
        assert made.status == 201
        tid = (await made.json())["id"]
        assert chat_tag_grants.has_grant_row(tid)
        resp = await client.delete(f"/api/chat/tags/{tid}", headers={"X-As-User": _NON_OWNER})
        assert resp.status == 403
    assert chat_tag_grants.has_grant_row(tid)
    assert any(t["id"] == tid for t in state._tags)


@pytest.mark.asyncio
@pytest.mark.parametrize("method,path,body", _VOCABULARY_WRITES)
async def test_an_owner_session_from_before_the_owner_was_set_must_sign_in_again(
    tmp_path, monkeypatch, method, path, body
):
    state, app = _owned_app(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        kwargs = {"headers": {"X-As-User": "local-app"}}
        if body is not None:
            kwargs["json"] = body
        resp = await getattr(client, method)(path, **kwargs)
        assert resp.status == 401
        assert (await resp.json())["code"] == "stale_session_reauth"
    assert state._tags == [_TAG]
    assert state._tag_boards == _COLS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({"X-As-User": _OWNER}, id="owner"),
        pytest.param({"X-As-User": _TEAMMATE}, id="shared-crew-teammate"),
        pytest.param(_INTERNAL, id="internal-caller"),
    ],
)
async def test_the_owner_a_teammate_and_an_internal_caller_keep_every_write(
    tmp_path, monkeypatch, headers
):
    create_rate_limit.reset_for_tests()
    try:
        state, app = _owned_app(tmp_path, monkeypatch)
        async with TestClient(TestServer(app)) as client:
            made = await client.post("/api/chat/tags", json={"name": "Fresh"}, headers=headers)
            assert made.status == 201
            tid = (await made.json())["id"]
            renamed = await client.patch(
                f"/api/chat/tags/{tid}", json={"name": "Fresher"}, headers=headers
            )
            assert renamed.status == 200
            column = await client.post(
                "/api/chat/tag-columns", json={"name": "Mine", "tag_ids": [tid]}, headers=headers
            )
            assert column.status == 201
            assert (await client.delete(f"/api/chat/tags/{tid}", headers=headers)).status == 200
    finally:
        create_rate_limit.reset_for_tests()
    assert state._tags == [_TAG]


@pytest.mark.asyncio
async def test_an_app_token_is_refused_every_tag_write_including_delete(tmp_path, monkeypatch):
    """An app is refused create, rename and delete alike, and the tag is kept."""
    state, app = _owned_app(tmp_path, monkeypatch)
    headers = {"X-As-App": "some-app"}
    async with TestClient(TestServer(app)) as client:
        made = await client.post("/api/chat/tags", json={"name": "Fresh"}, headers=headers)
        assert made.status == 403
        assert (await made.json())["code"] == "app_forbidden"
        renamed = await client.patch(
            "/api/chat/tags/t00000000001", json={"name": "X"}, headers=headers
        )
        assert renamed.status == 403
        assert (await renamed.json())["code"] == "app_forbidden"
        deleted = await client.delete("/api/chat/tags/t00000000001", headers=headers)
        assert deleted.status == 403
        assert (await deleted.json())["code"] == "app_forbidden"
    assert state._tags == [_TAG]


@pytest.mark.asyncio
async def test_a_channel_reachable_agent_is_refused_tag_delete(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    from kiro_crew.messaging.link import ChannelLink

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.owner_id = _OWNER
    state.get_or_create_slot("a")
    state._tags = [dict(_TAG)]
    link = ChannelLink(channel_type="discord", channel_id="42")
    monkeypatch.setattr(state.sessions, "get_mirror_link", MagicMock(return_value=link))
    headers = {"X-Session-Key": "dashboard:a", **_INTERNAL}
    # No app claim, as token auth leaves it for an internal caller acting as the person.
    app = _make_tags_app(state, authenticate_owner=False)
    async with TestClient(TestServer(app)) as client:
        made = await client.post("/api/chat/tags", json={"name": "Fresh"}, headers=headers)
        assert made.status == 403
        assert (await made.json())["code"] == "channel_reachable_caller"
        resp = await client.delete("/api/chat/tags/t00000000001", headers=headers)
        assert resp.status == 403
        assert (await resp.json())["code"] == "channel_reachable_caller"
    assert state._tags == [_TAG]

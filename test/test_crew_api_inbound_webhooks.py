"""``/v1/crew/inbound-webhooks``: the owner's webhook connections over the Crew API.

A real dashboard state, token store, chat list and idempotency store; no engine runs, since
no test here sends a message. Every answer is held to the OpenAPI schema it names.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from jsonschema import Draft202012Validator

from kiro_crew import webhooks
from kiro_crew.dashboard import crew_api_auth, crew_api_conversations
from kiro_crew.dashboard import crew_api_idempotency as idem
from kiro_crew.dashboard import crew_api_inbound_webhooks as inbound
from kiro_crew.dashboard import crew_api_instance, crew_api_scopes, route_access
from kiro_crew.dashboard.chat_utils_injected_rows import WEBHOOK_MESSAGE_KIND
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.crew_api_slot_chat_id import owner_chat_ids
from kiro_crew.dashboard.handlers import hooks
from kiro_crew.dashboard.webhook_queue import CONNECTION_META_KEY
from kiro_crew.history import ConversationLog

OWNER = "U_HOST_OWNER"
NEW = {"label": "CI", "target": {"kind": "new"}}
KEY = {"Idempotency-Key": "one-webhook"}
ROOT = Path(__file__).resolve().parents[1]
_SPEC = ROOT / "docs/request-for-change/assets/crew-api/components.yaml"


@pytest.fixture(scope="module")
def spec() -> dict[str, Any]:
    return yaml.safe_load(_SPEC.read_text(encoding="utf-8"))


class _Crew:
    def __init__(self, http: Any, state: Any, spec: dict[str, Any], tmp_path: Path) -> None:
        self.http, self.state, self.spec, self.tmp_path = http, state, spec, tmp_path

    async def call(
        self, method: str, path: str = "", body: Any = None, *, status: int, **headers: str
    ) -> dict[str, Any]:
        sent = {"json": body} if body is not None else {}
        resp = await self.http.request(method, inbound.PATH + path, headers=headers, **sent)
        answer = await resp.json()
        assert resp.status == status, answer
        assert resp.headers["X-Request-Id"]
        if status in (200, 201) and "token" in answer:
            assert resp.headers["Cache-Control"] == "no-store"
        return answer

    async def refused(self, *call: Any, status: int, code: str, **headers: str) -> None:
        answer = await self.call(*call, status=status, **headers)
        assert answer["error"]["code"] == code, answer

    async def make(self, body: Any = None, **headers: str) -> dict[str, Any]:
        made = await self.call("POST", "", body or NEW, status=201, **headers)
        self.holds("InboundWebhookSecrets", made)
        return made

    async def rows(self) -> list[dict[str, Any]]:
        answer = await self.call("GET", status=200)
        self.holds("InboundWebhookList", answer)
        return answer["data"]

    def holds(self, name: str, value: Any) -> None:
        schema = {"$ref": f"#/components/schemas/{name}", "components": self.spec["components"]}
        errors = [e.message for e in Draft202012Validator(schema).iter_errors(value)]
        assert not errors, errors

    async def chat(self, title: str = "Release") -> tuple[str, str]:
        """A listed chat's slot key and its Crew API id."""
        slot = self.state.get_or_create_slot(None)
        slot.title = title
        return slot.key, (await owner_chat_ids(self.state))[slot.key]


@web.middleware
async def _identity(request: web.Request, handler):
    request["app"] = ""
    request["user"] = request.headers.get("X-Test-User", OWNER)
    request["is_dashboard_user"] = True
    if request.headers.get("X-Test-Grant"):
        request["app"] = "local-grant:g1"
        request[CREDENTIAL_KEY] = SimpleNamespace(grant_id="g1")
    return await handler(request)


@pytest_asyncio.fixture
async def crew(tmp_path, monkeypatch, spec):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(hooks, "_installed_agent_names", lambda: {"writer"})
    state = _make_state(tmp_path)
    state.owner_id = OWNER
    state.context_builder = state.consolidator = state._hook_store = state.slack_client = None
    state.broadcast_ws = MagicMock()
    state.open_slots_restored = True
    state.conversation_log = ConversationLog()
    crew_api_instance._instance_id()
    app = web.Application(middlewares=[_identity])
    app["state"] = state
    app["allowed_origins"] = set()
    app[idem.STORE_KEY] = idem.IdempotencyStore(directory=tmp_path / "idem")
    app.router.add_get(inbound.PATH, inbound.api_inbound_webhooks_list)
    app.router.add_post(inbound.PATH, inbound.api_inbound_webhook_create)
    one = inbound.PATH + "/{webhook_id}"
    app.router.add_delete(one, inbound.api_inbound_webhook_delete)
    app.router.add_post(one + "/rotate", inbound.api_inbound_webhook_rotate)
    async with TestClient(TestServer(app)) as client:
        yield _Crew(client, state, spec, tmp_path)


def _bot(tmp_path: Path, name: str) -> None:
    (tmp_path / "config.json").write_text(
        json.dumps({"agents": {name: {"kiro_agent": "kirocrew"}}}), encoding="utf-8"
    )


# ── what is made ──


@pytest.mark.asyncio
async def test_a_webhook_to_a_chat_is_named_by_the_chat_lists_id(crew) -> None:
    slot_key, chat_id = await crew.chat()
    made = await crew.make({"label": "CI", "target": {"kind": "chat", "id": chat_id}})
    row = made["webhook"]
    assert row["target"] == {"kind": "chat", "id": chat_id, "label": "Release"}
    assert row["created_by"] == "owner" and row["url"].endswith("/api/hooks/send")
    assert made["signing_secret"] is None
    store = webhooks.token_store()
    assert store.verify(made["token"], stamp_used=False) == row["id"]
    assert webhooks.webhook_target(store.entry_for(row["id"]))["id"] == slot_key
    assert await crew.rows() == [row]


@pytest.mark.asyncio
async def test_a_webhook_to_a_bot_takes_and_gives_the_bots_name(crew) -> None:
    _bot(crew.tmp_path, "Release Helper")
    target = {"kind": "bot", "id": "Release Helper"}
    row = (await crew.make({"label": "CI", "target": target}))["webhook"]
    assert row["target"] == {**target, "label": "Release Helper"}
    _bot(crew.tmp_path, "Another")
    [row] = await crew.rows()
    assert row["target"]["id"] is None


@pytest.mark.asyncio
async def test_a_webhook_to_new_chats_takes_an_agent_or_none(crew) -> None:
    named = await crew.make({"label": "CI", "target": {"kind": "new", "id": "writer"}})
    assert named["webhook"]["target"] == {"kind": "new", "id": "writer", "label": "writer"}
    unnamed = await crew.make()
    assert unnamed["webhook"]["target"] == {"kind": "new", "id": None, "label": None}


@pytest.mark.asyncio
async def test_a_closed_chat_has_no_id_in_the_row(crew) -> None:
    slot_key, chat_id = await crew.chat()
    await crew.make({"label": "CI", "target": {"kind": "chat", "id": chat_id}})
    del crew.state._slots[slot_key]
    [row] = await crew.rows()
    assert (row["target"]["id"], row["target"]["label"]) == (None, "Release")


@pytest.mark.asyncio
async def test_the_secrets_are_in_no_later_answer_and_not_on_disk(crew) -> None:
    made = await crew.make({**NEW, "require_signature": True, "instruction": "Be brief."}, **KEY)
    assert made["signing_secret"] and made["webhook"]["instruction"] == "Be brief."
    listed = json.dumps(await crew.rows())
    kept = [p.read_text() for p in (crew.tmp_path / "idem").rglob("*") if p.is_file()]
    assert kept
    for secret in (made["token"], made["signing_secret"]):
        assert secret not in listed and not any(secret in text for text in kept)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "shown"),
    [("", "owner"), ("dashboard:tab-1", "chat"), ("app:build-watch", "app")],
)
async def test_the_row_says_who_made_it(crew, stored, shown) -> None:
    webhooks.token_store().create(
        "CI",
        require_signature=False,
        target={"kind": "new", "id": "", "label": ""},
        created_by=stored,
    )
    [row] = await crew.rows()
    assert row["created_by"] == shown


@pytest.mark.asyncio
async def test_a_token_that_starts_runs_of_its_own_is_no_part_of_this_api(crew) -> None:
    _, _, entry = webhooks.token_store().create("Runs", agent="writer")
    assert await crew.rows() == []
    path = f"/{entry['id']}"
    await crew.refused("DELETE", path, status=404, code="not_found")
    await crew.refused("POST", path + "/rotate", status=404, code="not_found")
    assert webhooks.token_store().count() == 1


# ── what is refused ──

_CHAT = "chat_" + "0" * 32


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ([], 400, "invalid_request"),
        ({}, 400, "invalid_request"),
        ({"label": "", "target": {"kind": "new"}}, 400, "invalid_request"),
        ({"label": 1, "target": {"kind": "new"}}, 400, "invalid_request"),
        ({"label": "CI"}, 400, "invalid_request"),
        ({"label": "CI", "target": {"kind": "folder", "id": "x"}}, 400, "invalid_request"),
        ({"label": "CI", "target": {"kind": "chat"}}, 400, "invalid_request"),
        ({"label": "CI", "target": {"kind": "new", "model": "x"}}, 400, "invalid_request"),
        ({**NEW, "agent": "writer"}, 400, "invalid_request"),
        ({**NEW, "require_signature": "yes"}, 400, "invalid_request"),
        ({**NEW, "instruction": "x" * 2001}, 400, "invalid_request"),
        ({"label": "CI", "target": {"kind": "new", "id": "Scout"}}, 400, "invalid_request"),
        ({"label": "CI", "target": {"kind": "chat", "id": _CHAT}}, 404, "not_found"),
        ({"label": "CI", "target": {"kind": "bot", "id": "nobody"}}, 404, "not_found"),
        ({"label": "CI", "target": {"kind": "new", "id": "nobody"}}, 404, "not_found"),
        ({**NEW, "instruction": "x" * 70_000}, 413, "payload_too_large"),
    ],
    ids=lambda value: repr(value)[:40],
)
async def test_a_refused_create_makes_nothing(crew, body, status, code) -> None:
    _bot(crew.tmp_path, "Scout")
    await crew.refused("POST", "", body, status=status, code=code)
    assert webhooks.token_store().count() == 0


@pytest.mark.asyncio
async def test_a_slot_key_is_not_a_chat_id(crew) -> None:
    slot_key, _ = await crew.chat()
    body = {"label": "CI", "target": {"kind": "chat", "id": slot_key}}
    await crew.refused("POST", "", body, status=404, code="not_found")


@pytest.mark.asyncio
async def test_past_the_stores_limit_is_403_and_a_delete_makes_room(crew, monkeypatch) -> None:
    monkeypatch.setattr(webhooks, "MAX_CONNECTIONS", 1)
    made = await crew.make()
    await crew.refused("POST", "", NEW, status=403, code="inbound_webhook_limit_reached")
    await crew.call("DELETE", f"/{made['webhook']['id']}", status=200)
    await crew.make()


CALLS = [
    ("GET", "", None),
    ("POST", "", NEW),
    ("DELETE", "/wht_x", None),
    ("POST", "/wht_x/rotate", {}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [{"X-Test-Grant": "1"}, {"X-Test-User": "U_TEAMMATE"}])
@pytest.mark.parametrize("call", CALLS, ids=lambda call: f"{call[0]} {call[1]}")
async def test_only_the_machine_owner_is_served(crew, caller, call) -> None:
    await crew.refused(*call, status=403, code="owner_only", **caller)
    assert webhooks.token_store().count() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("call", CALLS, ids=lambda call: f"{call[0]} {call[1]}")
async def test_an_unreadable_store_is_503_and_stays_as_it_is(crew, call) -> None:
    path = webhooks.token_store().path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    await crew.refused(*call, status=503, code="instance_unavailable")
    assert path.read_text(encoding="utf-8") == "{not json"


# ── rotate and delete ──


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "both"), [(None, False), ({"overlap_seconds": 60}, True)])
async def test_a_rotate_replaces_the_token(crew, body, both) -> None:
    made = await crew.make()
    webhook_id = made["webhook"]["id"]
    rotated = await crew.call("POST", f"/{webhook_id}/rotate", body, status=200)
    crew.holds("InboundWebhookSecrets", rotated)
    assert rotated["webhook"]["id"] == webhook_id and rotated["token"] != made["token"]
    assert rotated["webhook"]["rotated_at"]
    assert (rotated["webhook"]["previous_token_expires_at"] is not None) is both
    store = webhooks.token_store()
    assert store.verify(rotated["token"]) is not None
    assert (store.verify(made["token"]) is not None) is both


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"overlap_seconds": 3601}, {"overlap_seconds": "1"}, {"x": 1}])
async def test_a_refused_rotate_keeps_the_token(crew, body) -> None:
    made = await crew.make()
    path = f"/{made['webhook']['id']}/rotate"
    await crew.refused("POST", path, body, status=400, code="invalid_request")
    assert webhooks.token_store().verify(made["token"]) is not None


@pytest.mark.asyncio
async def test_an_expired_webhook_is_listed_but_not_rotated(crew) -> None:
    _, _, entry = webhooks.token_store().create(
        "CI",
        require_signature=False,
        target={"kind": "new", "id": "", "label": ""},
        created_by="dashboard:tab-1",
        expires_at=time.time() - 60,
    )
    path = f"/{entry['id']}"
    assert [row["id"] for row in await crew.rows()] == [entry["id"]]
    before = webhooks.token_store().entry_for(entry["id"])
    refusal = ("POST", path + "/rotate")
    # A refusal frees its key, so the same key gets the same answer again.
    for _ in range(2):
        await crew.refused(*refusal, status=409, code="inbound_webhook_expired", **KEY)
    assert webhooks.token_store().entry_for(entry["id"]) == before
    await crew.call("DELETE", path, status=200)


@pytest.mark.asyncio
async def test_a_deleted_webhook_is_gone(crew) -> None:
    made = await crew.make()
    path = f"/{made['webhook']['id']}"
    answer = await crew.call("DELETE", path, status=200)
    assert answer == {
        "id": made["webhook"]["id"],
        "object": "inbound_webhook.deleted",
        "deleted": True,
    }
    assert webhooks.token_store().verify(made["token"]) is None
    await crew.refused("DELETE", path, status=404, code="not_found")


@pytest.mark.asyncio
async def test_a_deleted_webhooks_waiting_messages_are_dropped(crew) -> None:
    slot_key, chat_id = await crew.chat()
    slot = crew.state._slots[slot_key]
    ids = []
    for label in ("Leaked", "Kept"):
        made = await crew.make({"label": label, "target": {"kind": "chat", "id": chat_id}})
        ids.append(made["webhook"]["id"])
        slot.queue_append(label, kind=WEBHOOK_MESSAGE_KIND, meta={CONNECTION_META_KEY: ids[-1]})
    await crew.call("DELETE", f"/{ids[0]}", status=200)
    assert [entry["content"] for entry in slot._queue] == ["Kept"]


@pytest.mark.asyncio
async def test_each_change_writes_one_audit_row_that_names_the_token(crew, monkeypatch) -> None:
    log = MagicMock()
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: log)
    monkeypatch.setattr(hooks, "_sel", lambda: log)
    made = await crew.make()
    webhook_id = made["webhook"]["id"]
    await crew.call("POST", f"/{webhook_id}/rotate", status=200)
    await crew.call("DELETE", f"/{webhook_id}", status=200)
    rows = [call.kwargs for call in log.log_api_access.call_args_list]
    assert [row["operation"] for row in rows] == [
        "webhooks.token_create",
        "webhooks.token_rotate",
        inbound.DELETE_OPERATION,
    ]
    for row in rows:
        assert row["source"] == "crew_api" and row["resources"].startswith(f"token:{webhook_id}")


# ── Idempotency-Key ──


@pytest.mark.asyncio
async def test_a_retried_create_makes_no_second_webhook(crew) -> None:
    await crew.make(**KEY)
    await crew.refused("POST", "", NEW, status=404, code="idempotency_result_gone", **KEY)
    other = {**NEW, "label": "Other"}
    await crew.refused("POST", "", other, status=422, code="idempotency_key_reused", **KEY)
    assert len(await crew.rows()) == 1


@pytest.mark.asyncio
async def test_a_refused_create_leaves_its_key_free(crew) -> None:
    body = {"label": "CI", "target": {"kind": "bot", "id": "Scout"}}
    await crew.refused("POST", "", body, status=404, code="not_found", **KEY)
    _bot(crew.tmp_path, "Scout")
    await crew.make(body, **KEY)


@pytest.mark.asyncio
async def test_a_retried_rotate_keeps_the_first_new_token(crew) -> None:
    path = f"/{(await crew.make())['webhook']['id']}/rotate"
    rotated = await crew.call("POST", path, status=200, **KEY)
    await crew.refused("POST", path, None, status=404, code="idempotency_result_gone", **KEY)
    assert webhooks.token_store().verify(rotated["token"]) is not None


# ── the tables ──


def test_no_scope_and_no_app_reach_the_routes() -> None:
    routes = {
        ("GET", inbound.PATH): inbound.LIST_OPERATION,
        ("POST", inbound.PATH): inbound.CREATE_OPERATION,
        ("DELETE", inbound.PATH + "/{webhook_id}"): inbound.DELETE_OPERATION,
        ("POST", inbound.PATH + "/{webhook_id}/rotate"): inbound.ROTATE_OPERATION,
    }
    for route, operation in routes.items():
        assert route not in crew_api_auth.APP_SERVED_ROUTES
        assert crew_api_scopes.ROUTES[route].scopes == frozenset()
        assert route_access.ROUTES[route].action == operation

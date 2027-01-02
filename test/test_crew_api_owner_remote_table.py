"""What the documents say the owner's remote credential can do, and what each call answers.

One table holds every request field the contract gives the routes on
``crew_api_owner_remote.ROUTES``, each with values and the answer to them. The tests hold two
things to it: the RFC's scope table with the contract, and the real routes. A route or a field
added to the list or to the contract fails here until a person writes its row; a new Bot field
gets a 403 row by itself.
"""

from __future__ import annotations

import functools
import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import test_crew_api_owner_bot_config as bot_tests
import test_crew_api_owner_remote as remote_tests
import test_crew_api_responses as turn_tests
from aiohttp import web
from guide_route_helpers import run_guide_app
from member_goals_helpers import ORDINARY
from test_crew_api_approvals import _background, _cancel, _native

from kiro_crew.dashboard import (
    crew_api_auth,
    crew_api_models,
    crew_api_owner_remote,
    crew_api_responses,
    handlers,
)
from kiro_crew.dashboard import routes as routes_pkg

# Fixtures of the other modules, registered by import.
audit, clock, store = remote_tests.audit, remote_tests.clock, remote_tests.store
bot, held = remote_tests.bot, remote_tests.held
client, gateway = remote_tests.client, remote_tests.gateway

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads(
    (ROOT / "packages/crew-sdk/spec/crew-api.openapi.json").read_text(encoding="utf-8")
)
RFC = (ROOT / "docs/request-for-change/rfc-crew-api.md").read_text(encoding="utf-8")

RESPONSE, INPUT_ITEMS = "/v1/responses/{response_id}", "/v1/responses/{response_id}/input_items"
CANCEL, APPROVALS = RESPONSE + "/cancel", remote_tests.APPROVAL
APPROVAL, BOTS, BOT = APPROVALS + "/{approval_id}", "/v1/crew/owner/bots", remote_tests.BOT
#: Headers every route takes, which change no answer.
COMMON = {"Crew-API-Version", "X-Request-Id"}
OK = (200, None)
MALFORMED = (400, "invalid_request")
UNSERVED = (422, "capability_unavailable")
FORBIDDEN = (403, "insufficient_scope")
SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
FORMAT = {"type": "json_schema", "name": "answer", "schema": SCHEMA}


def _parts(*parts: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"role": "user", "content": list(parts)}]


#: Route -> request field -> ``(value, answer)`` pairs; an answer is ``(status, code)``.
#: ``""`` is the request with no optional field.
TABLE: dict[tuple[str, str], dict[str, list[tuple[Any, tuple[int, str | None]]]]] = {
    ("POST", "/v1/responses"): {
        "": [(None, OK)],
        "model": [("scout", OK), ("nobody", (404, "model_not_found")), ("", MALFORMED)],
        "input": [
            ("hi", OK),
            (_parts({"type": "input_text", "text": "hi"}), OK),
            (_parts({"type": "input_file", "file_id": "file_" + "a" * 24}), UNSERVED),
            (_parts({"type": "input_image", "file_id": "file_" + "a" * 24}), UNSERVED),
            ([], MALFORMED),
        ],
        "background": [(True, OK), (False, OK), ("yes", MALFORMED)],
        "stream": [(True, OK), (False, OK), ("yes", MALFORMED)],
        "store": [(True, OK), (False, (400, "unsupported_parameter"))],
        "instructions": [("Be brief", OK), (1, MALFORMED)],
        "metadata": [({"run": "1"}, OK), ({"run": 1}, MALFORMED)],
        "conversation": [("conv_" + "a" * 24, (404, "not_found")), (1, MALFORMED)],
        "previous_response_id": [("resp_" + "a" * 24, (404, "not_found")), (1, MALFORMED)],
        "reasoning": [({"effort": "low"}, OK), ({"summary": "auto"}, UNSERVED)],
        "text": [
            ({"format": {"type": "text"}}, OK),
            ({"format": FORMAT}, OK),
            ({"format": {"type": "xml"}}, MALFORMED),
        ],
        "tools": [([], OK), ([{"type": "function", "name": "f"}], UNSERVED)],
        "tool_choice": [("auto", OK), ("none", UNSERVED), ("required", MALFORMED)],
        "temperature": [(0.5, OK)],
        "top_p": [(0.5, OK)],
        "max_output_tokens": [(100, OK)],
        # A cap only lowers what a turn may spend.
        "crew": [
            ({"max_credits": 5}, OK),
            ({"max_credits": 0}, MALFORMED),
            ({"other": 1}, (400, "unsupported_parameter")),
        ],
        "Idempotency-Key": [("night-1", OK)],
    },
    ("GET", RESPONSE): {
        "": [(None, OK)],
        "stream": [("true", OK), ("maybe", MALFORMED)],
        # Read with ``stream``: alone it has nothing to resume.
        "starting_after": [("0", OK), ("x", MALFORMED)],
    },
    ("GET", INPUT_ITEMS): {
        "": [(None, OK)],
        "after": [("item_none", MALFORMED)],
        "limit": [("1", OK), ("0", MALFORMED)],
        "order": [("asc", OK), ("up", MALFORMED)],
    },
    ("POST", CANCEL): {"": [(None, OK)], "Idempotency-Key": [("night-1", OK)]},
    ("GET", "/v1/models"): {"": [(None, OK)]},
    ("GET", APPROVALS): {
        "": [(None, OK)],
        "state": [("pending", OK), ("allowed", OK), ("lost", MALFORMED)],
        "conversation": [("conv_" + "a" * 24, OK)],
        "client_id": [("app_none", OK)],
        "after": [("apr_none", MALFORMED)],
        "limit": [("1", OK), ("0", MALFORMED)],
    },
    ("GET", APPROVAL): {"": [(None, OK)]},
    ("POST", APPROVAL + "/decision"): {
        "": [(None, MALFORMED)],
        "decision": [("allow", OK), ("deny", OK), ("always", MALFORMED)],
    },
    ("GET", "/v1/crew/info"): {"": [(None, OK)]},
    ("GET", BOTS): {"": [(None, OK)]},
    ("GET", BOT): {"": [(None, OK)], "member": [(ORDINARY, OK), ("nobody", (404, "not_found"))]},
    ("GET", BOT + "/goals"): {
        "": [(None, (400, "missing_member"))],
        "member": [(ORDINARY, OK), ("nobody", (404, "member_not_found"))],
    },
    ("PUT", BOT): {
        "": [(None, (201, None))],
        "display_name": [("Night", (201, None))],
        "description": [("Runs", (201, None))],
        "model": [("claude-sonnet-4", (201, None)), (1, MALFORMED)],
        "approval_mode": [("normal", (201, None)), ("trust", FORBIDDEN)],
    },
    ("PATCH", BOT): {
        "": [(None, OK)],
        "display_name": [("Night", OK)],
        "description": [("Runs", OK)],
        "model": [("claude-sonnet-4", OK), (1, MALFORMED)],
        "approval_mode": [("normal", OK), ("trust", FORBIDDEN)],
        "member": [(remote_tests.NEW, OK), ("nobody", (404, "not_found"))],
    },
    ("DELETE", BOT): {
        "": [(None, OK)],
        "member": [(remote_tests.NEW, OK), ("nobody", (404, "not_found"))],
    },
    ("GET", BOT + "/health"): {
        "": [(None, OK)],
        "member": [(remote_tests.NEW, OK), ("nobody", (404, "not_found"))],
    },
    # A Bot with no open chat: the answer says the restart was let in and found none.
    ("POST", BOT + "/restart"): {
        "": [(None, (409, "no_chat"))],
        "member": [(remote_tests.NEW, (409, "no_chat")), ("nobody", (404, "not_found"))],
        "Idempotency-Key": [("night-1", (409, "no_chat"))],
        "conversation": [
            ("keep", (409, "no_chat")),
            ("new", (409, "no_chat")),
            ("old", MALFORMED),
        ],
    },
}
SETS = remote_tests.SETS


def _resolve(node: Any) -> Any:
    while isinstance(node, dict) and "$ref" in node:
        found: Any = CONTRACT
        for key in node["$ref"][2:].split("/"):
            found = found[key.replace("~1", "/")]
        node = found
    return node


def _properties(schema: Any) -> set[str]:
    schema = _resolve(schema)
    names = set(schema.get("properties", {}))
    for word in ("allOf", "oneOf", "anyOf"):
        for part in schema.get(word, []):
            names |= _properties(part)
    return names


def _operation(route: tuple[str, str]) -> tuple[set[str], set[str], set[str]]:
    """The query and header fields, the body fields and the statuses the contract gives."""
    item = CONTRACT["paths"][route[1]]
    operation = item[route[0].lower()]
    given = [_resolve(p) for p in item.get("parameters", []) + operation.get("parameters", [])]
    beside = {p["name"] for p in given if p["in"] != "path"} - COMMON
    content = _resolve(operation.get("requestBody", {})).get("content", {})
    body = {name for kind in content.values() for name in _properties(kind["schema"])}
    return beside, body, set(operation["responses"])


ROWS = [
    pytest.param(route, field, value, answer, id=f"{' '.join(route)} {field}={value!r:.60}")
    for route, fields in TABLE.items()
    for field, pairs in fields.items()
    for value, answer in pairs
]
#: Every other field of a Bot is refused whatever its value is.
ROWS += [
    pytest.param(route, field, "x", FORBIDDEN, id=f"{' '.join(route)} {field}")
    for route in (("PUT", BOT), ("PATCH", BOT))
    for field in sorted(_operation(route)[1] - set(TABLE[route]))
]


def test_the_rfc_lists_the_routes_the_gate_lets_in() -> None:
    section = RFC.split("#### Remote owner credential", 1)[1].split("\n#", 1)[0]
    listed: dict[str, set[tuple[str, str]]] = {}
    for scope, cell in re.findall(r"^ +\| `([a-z]+:[a-z]+)` \| (.+) \|$", section, re.MULTILINE):
        keys = set()
        for verbs, path in re.findall(r"((?:`?[A-Z]+`?,? (?:and )?)+)`?(/v1/[^`]+)`", cell):
            keys |= {(verb, path) for verb in re.findall(r"GET|POST|PUT|PATCH|DELETE", verbs)}
        for name in re.findall(r"its `(\w+)`", cell):
            base = next(path for _verb, path in sorted(keys) if path.endswith("}"))
            keys.add(("POST" if name == "cancel" else "GET", f"{base}/{name}"))
        listed[scope] = keys
    assert listed == {scope: set(keys) for scope, keys in crew_api_owner_remote.ROUTES.items()}


def test_the_limits_written_for_it_are_the_ones_it_meets() -> None:
    """No route tells it its limits, so the two documents do."""
    spec = (ROOT / "docs/system-specs/modules/dashboard-token-auth.md").read_text(encoding="utf-8")
    requests = f"{crew_api_auth.REQUESTS_PER_MINUTE} requests in any 60 seconds"
    prompt = f"{crew_api_responses._MAX_PROMPT_BYTES:,} bytes"
    for text in (RFC.split("#### Remote owner credential", 1)[1], spec):
        assert requests in text and prompt in text


def test_the_reference_names_it_on_the_routes_that_serve_it_and_no_other() -> None:
    index = (ROOT / "docs/reference/crew-api/README.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| \[`([A-Z]+) (/v1/[^`]+)`\].*remote owner credential", index, re.M)
    assert set(rows) == set(crew_api_owner_remote.LISTED)


def test_every_listed_route_and_field_has_a_row() -> None:
    assert set(TABLE) == set(crew_api_owner_remote.LISTED)
    for route, fields in TABLE.items():
        beside, body, _statuses = _operation(route)
        if route in (("PUT", BOT), ("PATCH", BOT)):
            # The rest are refused, and get their rows from the contract above.
            body = body & crew_api_owner_remote.BOT_FIELDS
        assert set(fields) - {""} == beside | body, route


def test_the_contract_declares_every_answer_the_credential_gets() -> None:
    for route, fields in TABLE.items():
        _beside, _body, statuses = _operation(route)
        # Every request can be refused by the gate: the token, the scope, the limit.
        wanted = {401, 403, 429} | {answer[0] for pairs in fields.values() for _v, answer in pairs}
        assert {str(status) for status in wanted} <= statuses, route
        text = CONTRACT["paths"][route[1]][route[0].lower()]["description"]
        scopes = {s for s, keys in crew_api_owner_remote.ROUTES.items() if route in keys}
        told = re.split(r'\(RFC, "Remote owner credential"\) is served too, with ', text)[1]
        named = re.match(r"[a-z]+:[a-z]+(?: or [a-z]+:[a-z]+)*", told)
        assert named is not None and set(named[0].split(" or ")) == scopes, route
        # No other scope later in that sentence, however it is joined on.
        sentence = re.split(r"\.(?:\s|$)", told)[0]
        assert set(re.findall(r"[a-z]+:[a-z]+", sentence)) == scopes, route


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes", SETS, ids="+".join)
async def test_every_row_is_let_in_by_its_scope_alone(gateway, monkeypatch, scopes) -> None:
    """The real gate, for every set of scopes: a refusal reads no field."""
    monkeypatch.setattr(crew_api_auth, "_spend_request", lambda *_a: None)
    token = await remote_tests._token(gateway, await remote_tests._made(gateway, scopes=scopes))
    for method, path in TABLE:
        resp = await remote_tests._send(gateway, method, remote_tests._concrete(path), token=token)
        opened = any((method, path) in crew_api_owner_remote.ROUTES[scope] for scope in scopes)
        if opened:
            assert (resp.status, (await resp.json()).get("in")) == (200, True), (method, path)
        else:
            assert await remote_tests._code(resp) == FORBIDDEN, (method, path)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["conversation", "previous_response_id"])
async def test_it_continues_its_own_conversation(client, field) -> None:
    _response, first = await remote_tests._ask_remote(client)
    named = first["conversation"]["id"] if field == "conversation" else first["id"]
    response, second = await remote_tests._ask_remote(client, {**turn_tests.ASK, field: named})
    assert response.status == 200, second
    assert second["conversation"] == first["conversation"]


def _request(route, field, value, base) -> dict[str, Any]:
    """The query, headers and JSON body of one row."""
    beside, body, _statuses = _operation(route)
    sent: dict[str, Any] = {"params": {}, "headers": {}, "json": dict(base) if body else None}
    if field in body:
        sent["json"][field] = value
    elif field == "Idempotency-Key":
        sent["headers"][field] = value
    elif field in beside:
        sent["params"][field] = value
        if field == "starting_after":
            sent["params"]["stream"] = "true"
    return sent


def _least(route) -> frozenset[str]:
    """One scope that opens *route*: no other one may change its answer."""
    return frozenset({next(s for s, keys in crew_api_owner_remote.ROUTES.items() if route in keys)})


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("route", "field", "value", "answer"), [r for r in ROWS if not r.values[0][1].startswith(BOTS)]
)
async def test_a_route_answers_its_row(
    client, held, monkeypatch, route, field, value, answer
) -> None:
    models = AsyncMock(return_value=[{"id": turn_tests.MODEL}])
    monkeypatch.setattr(crew_api_models, "usable_models_off_loop", models)
    method, path = route
    if "{response_id}" in path:
        _response, made = await remote_tests._ask_remote(client)
        path = path.format(response_id=made["id"])
    if path.startswith(APPROVALS):
        _native(client.state, "rid")
        listed = await client.get(APPROVALS, headers=remote_tests.AS_REMOTE)
        path = path.format(approval_id=(await listed.json())["data"][0]["id"])
    held.credential = remote_tests._with(scopes=_least(route))
    sent = _request(route, field, value, turn_tests.ASK if path == "/v1/responses" else {})
    sent["headers"].update(remote_tests.AS_REMOTE)
    resp = await client.request(method, path, **sent)
    text = await resp.text()
    code = None if resp.status < 400 else json.loads(text)["error"]["code"]
    assert (resp.status, code) == answer, text


@functools.cache
def _bot_routes() -> list[tuple[str, str, Any]]:
    """The listed Bot routes as the gateway registers them, with their handlers."""
    app = web.Application()
    routes_pkg.register_all(app)
    served = [
        (route.method, route.resource.canonical, route.handler)
        for route in app.router.routes()
        if route.resource is not None
    ]
    listed = crew_api_owner_remote.LISTED
    return [row for row in served if row[:2] in listed and row[1].startswith(BOTS)]


@pytest.mark.parametrize(
    ("route", "field", "value", "answer"), [r for r in ROWS if r.values[0][1].startswith(BOTS)]
)
def test_a_bot_route_answers_its_row(bot, route, field, value, answer) -> None:
    method, path = route
    credential = remote_tests._with(scopes=_least(route))
    name = remote_tests.NEW
    if method in ("PATCH", "DELETE") or path.endswith(("/health", "/restart")):
        name = remote_tests._bots(bot, "PUT", name, remote_tests.TERMS)[1]["slug"]
    elif method == "GET":
        name = bot["slug"]
    base = {"approval_mode": "normal"} if method == "PUT" else {}
    create = ("POST", "/api/agents", handlers.api_kirocrew_agents_create)
    routes = [(m, p, remote_tests._as(credential, handler)) for m, p, handler in _bot_routes()]
    sent = _request(route, field, value, base)

    async def go(http):
        sent["headers"]["X-Test-Auth"] = "owner"
        resp = await http.request(method, path.format(slug=name), **sent)
        return resp.status, await resp.json()

    status, body = run_guide_app(go, bot["state"], extra_routes=[*bot_tests.TWINS, create, *routes])
    assert (status, None if status < 400 else body["error"]["code"]) == answer, body


@pytest.mark.asyncio
async def test_a_background_security_rule_card_is_the_dashboards_too(client) -> None:
    """A sub-agent's card, which waits in the coordinator and not in a chat."""
    task = await _background(client.state, "rid")
    client.state._pending_approvals["rid"][remote_tests.deny_override.DENY_OVERRIDE_META_KEY] = "x"
    listed = await client.get(APPROVALS, headers=remote_tests.AS_REMOTE)
    (waiting,) = (await listed.json())["data"]
    path = f"{APPROVALS}/{waiting['id']}/decision"
    refused = await client.post(path, json={"decision": "allow"}, headers=remote_tests.AS_REMOTE)
    assert await remote_tests._code(refused) == (403, "approval_requires_dashboard")
    assert not task.done()
    # As the refusal says, deny works, and an answered card takes no second answer.
    denied = await client.post(path, json={"decision": "deny"}, headers=remote_tests.AS_REMOTE)
    assert (denied.status, (await denied.json())["state"]) == (200, "denied")
    again = await client.post(path, json={"decision": "allow"}, headers=remote_tests.AS_REMOTE)
    assert await remote_tests._code(again) == (409, "approval_already_resolved")
    await _cancel(task)

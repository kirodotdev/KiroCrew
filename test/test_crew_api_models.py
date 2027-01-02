"""``GET /v1/models`` against the Crew API contract: the ids a turn can name."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from crew_api_published_credential import (  # noqa: F401 -- autouse fixture
    published_credential_holds,
)

from kiro_crew import redaction_seams
from kiro_crew.agent_discovery_parts.spec_fields import AgentInfo
from kiro_crew.dashboard import crew_api_auth
from kiro_crew.dashboard import crew_api_models as models
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.dashboard.handlers.core import _SENSITIVE_MASK
from kiro_crew.dashboard.local_authorization import LocalCredential
from kiro_crew.testing.synthetic_credentials import github_classic

OWNER = "U_OWNER"
SECRET = github_classic(seed=13)


def _request(*, app_claim: str = "") -> web.Request:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER)
    request = make_mocked_request("GET", "/v1/models", app=app)
    request["app"] = app_claim
    request["user"] = OWNER
    return request


def _catalog(monkeypatch, bots: list[str], templates: list[tuple[str, str]]) -> None:
    cfg = SimpleNamespace(agents={name: object() for name in bots})
    monkeypatch.setattr(models.KiroCrewConfig, "load", lambda: cfg)
    monkeypatch.setattr(
        models,
        "list_agents",
        lambda: [
            AgentInfo(name=name, filename=f"{name}.json", description=text, model="auto")
            for name, text in templates
        ],
    )


@pytest.mark.asyncio
async def test_the_owner_gets_the_list_in_the_openai_shape(monkeypatch) -> None:
    import json

    _catalog(monkeypatch, [], [("writer", "writes")])
    resp = await models.api_models(_request())
    assert resp.status == 200
    assert resp.headers["X-Request-Id"].startswith("req_")
    assert resp.headers["Crew-API-Version"] == "1.0"
    assert json.loads(resp.body) == {
        "object": "list",
        "data": [
            {
                "id": "writer",
                "object": "model",
                "owned_by": "crew",
                "crew": {"kind": "agent", "name": "writer", "description": "writes"},
            }
        ],
    }


@pytest.mark.asyncio
async def test_an_app_token_is_refused_and_nothing_is_read(monkeypatch) -> None:
    import json

    def _no_read():
        raise AssertionError("a refused caller must not reach the catalog")

    monkeypatch.setattr(models, "usable_models", _no_read)
    resp = await models.api_models(_request(app_claim="someapp"))
    error = json.loads(resp.body)["error"]
    assert resp.status == 403
    assert (error["type"], error["code"]) == ("permission_error", "owner_only")
    assert error["request_id"] == resp.headers["X-Request-Id"]


@pytest.fixture
def judged(monkeypatch) -> list[object]:
    """Every text the list judges for a secret, in order."""
    models.context.current_context()  # its first read installs the rules, which is a change
    texts: list[object] = []
    mask = models._roster_mask
    monkeypatch.setattr(models, "_roster_mask", lambda text: (texts.append(text), mask(text))[1])
    return texts


def test_an_unchanged_list_is_judged_once(monkeypatch, judged) -> None:
    """The sidebar asks after every change, and judging 200 agents takes 80 ms."""
    _catalog(
        monkeypatch,
        ["scout", SECRET],
        [("writer", "writes"), (f"bot {SECRET}", "leaks"), ("reviewer", f"uses {SECRET}")],
    )
    first = models.usable_models()
    assert [row["id"] for row in first] == ["scout", "writer", "reviewer"]
    assert first[2]["crew"]["description"] == _SENSITIVE_MASK
    assert f"uses {SECRET}" in judged
    judged.clear()
    first[1]["crew"]["description"] = first[1]["id"] = "a caller's own edit"
    again = models.usable_models()
    assert judged == []
    assert [row["id"] for row in again] == ["scout", "writer", "reviewer"]
    assert again[1]["crew"]["description"] == "writes"


@pytest.mark.parametrize(
    "change",
    [
        lambda patch: _catalog(patch, ["scout"], [("writer", f"has {SECRET}")]),
        lambda patch: _catalog(patch, ["scout"], [(SECRET, "writes")]),
        lambda patch: _catalog(patch, ["scout", SECRET], [("writer", "writes")]),
        lambda patch: patch.setattr(models.context, "governance_generation", lambda: -1),
        lambda patch: patch.setattr(redaction_seams, "generation", lambda: -1),
    ],
    ids=["a description", "a name", "a Bot", "the installed rules", "the redaction setting"],
)
def test_a_change_is_judged_at_once(monkeypatch, judged, change) -> None:
    _catalog(monkeypatch, ["scout"], [("writer", "writes")])
    models.usable_models()
    judged.clear()
    change(monkeypatch)
    assert SECRET not in str(models.usable_models())
    assert judged


def test_an_answer_of_the_baseline_rules_is_not_kept(monkeypatch, judged) -> None:
    """A host whose own rules could not run may have let through what they mask."""
    _catalog(monkeypatch, [], [("writer", "writes")])
    failures, mask = [0], models._roster_mask

    def _judge_while_a_rule_fails(text: str) -> str:
        failures[0] = 1
        return mask(text)

    monkeypatch.setattr(models.context, "_redact_degrades", lambda: failures[0])
    monkeypatch.setattr(models, "_roster_mask", _judge_while_a_rule_fails)
    models.usable_models()
    failures[0] = 0  # as another thread reads it, where no rule has failed
    judged.clear()
    models.usable_models()
    assert judged


def _app_request(scopes: set[str] | None) -> web.Request:
    """A request token auth marked as a local grant's, with its credential when *scopes* is given."""
    request = _request(app_claim="local-grant:grt_1")
    request["user"] = "app:grt_1"
    request["is_dashboard_user"] = False
    if scopes is not None:
        request[CREDENTIAL_KEY] = LocalCredential(
            client_id="test-app", grant_id="grt_1", scopes=frozenset(scopes), namespace="app:test"
        )
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes", [set(), {"artifacts:read"}])
async def test_a_verified_app_credential_gets_an_empty_list_whatever_its_scopes(
    monkeypatch, scopes
) -> None:
    import json

    bots = ["scout", "planner"]
    templates = [("writer", "writes"), ("reviewer", "reviews")]
    _catalog(monkeypatch, bots, templates)

    def _no_read():
        pytest.fail("an app caller must not read the owner catalog")

    monkeypatch.setattr(models, "usable_models", _no_read)
    monkeypatch.setattr(models, "list_agents", _no_read)
    monkeypatch.setattr(models.KiroCrewConfig, "load", _no_read)
    resp = await models.api_models(_app_request(scopes))
    assert resp.status == 200
    assert json.loads(resp.body) == {"object": "list", "data": []}
    assert all(name.encode() not in resp.body for name in bots + [name for name, _ in templates])


@pytest.mark.asyncio
async def test_the_owner_keeps_the_full_catalog_byte_for_byte(monkeypatch) -> None:
    import json

    _catalog(monkeypatch, ["scout", "planner"], [("writer", "writes"), ("reviewer", "reviews")])
    expected = {
        "object": "list",
        "data": [
            {
                "id": "scout",
                "object": "model",
                "owned_by": "crew",
                "crew": {"kind": "bot", "name": "scout"},
            },
            {
                "id": "planner",
                "object": "model",
                "owned_by": "crew",
                "crew": {"kind": "bot", "name": "planner"},
            },
            {
                "id": "writer",
                "object": "model",
                "owned_by": "crew",
                "crew": {"kind": "agent", "name": "writer", "description": "writes"},
            },
            {
                "id": "reviewer",
                "object": "model",
                "owned_by": "crew",
                "crew": {"kind": "agent", "name": "reviewer", "description": "reviews"},
            },
        ],
    }
    monkeypatch.setattr(
        models, "models_for_grant", lambda credential: pytest.fail("the owner used an app grant")
    )
    resp = await models.api_models(_request())
    assert resp.status == 200
    assert resp.body == json.dumps(expected).encode()


@pytest.mark.asyncio
async def test_an_app_list_comes_only_from_its_verified_grant(monkeypatch) -> None:
    import json

    _catalog(monkeypatch, ["scout", "planner"], [("writer", "writes"), ("reviewer", "reviews")])
    request = _app_request(set())
    row = {
        "id": "granted-agent",
        "object": "model",
        "owned_by": "crew",
        "crew": {"kind": "agent", "name": "granted-agent"},
    }

    def _for_grant(credential):
        assert credential is request[CREDENTIAL_KEY]
        return [row]

    monkeypatch.setattr(models, "models_for_grant", _for_grant)
    monkeypatch.setattr(models, "usable_models", lambda: pytest.fail("the catalog was read"))
    resp = await models.api_models(request)
    assert resp.status == 200
    assert json.loads(resp.body) == {"object": "list", "data": [row]}


@pytest.mark.asyncio
async def test_an_app_identity_with_no_verified_credential_is_refused(monkeypatch) -> None:
    import json

    monkeypatch.setattr(models, "usable_models", lambda: pytest.fail("the catalog was read"))
    resp = await models.api_models(_app_request(None))
    assert (resp.status, json.loads(resp.body)["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
async def test_a_credential_is_refused_once_models_leaves_the_served_list(monkeypatch) -> None:
    import json

    monkeypatch.setattr(models, "usable_models", lambda: pytest.fail("the catalog was read"))
    monkeypatch.setattr(crew_api_auth, "APP_SERVED_ROUTES", frozenset())
    resp = await models.api_models(_app_request({"responses:write"}))
    assert (resp.status, json.loads(resp.body)["error"]["code"]) == (403, "owner_only")
    assert resp.headers["X-Request-Id"].startswith("req_")


@pytest.mark.asyncio
async def test_a_route_that_names_no_app_route_refuses_a_verified_credential() -> None:
    import json

    async def _handler(request: web.Request) -> web.Response:
        pytest.fail("the handler ran")

    resp = await owner_route(_handler, "test.op")(_app_request({"responses:write"}))
    assert (resp.status, json.loads(resp.body)["error"]["code"]) == (403, "owner_only")


@pytest.mark.asyncio
async def test_a_catalog_error_is_a_contract_error(monkeypatch) -> None:
    import json

    def _unavailable():
        raise web.HTTPServiceUnavailable(reason="catalog unavailable")

    monkeypatch.setattr(models, "usable_models", _unavailable)
    resp = await models.api_models(_request())
    error = json.loads(resp.body)["error"]
    assert resp.status == 503
    assert error["type"] == "server_error"
    assert error["request_id"] == resp.headers["X-Request-Id"]
    assert resp.headers["Crew-API-Version"] == "1.0"


def test_a_bot_shadows_a_template_of_its_name_and_an_unsafe_name_is_left_out(monkeypatch) -> None:
    _catalog(monkeypatch, ["scout", "bad\x1bname"], [("scout", "template"), ("writer", "")])
    assert [(row["id"], row["crew"]) for row in models.usable_models()] == [
        ("scout", {"kind": "bot", "name": "scout"}),
        ("writer", {"kind": "agent", "name": "writer"}),
    ]


def test_a_credential_shaped_template_description_is_masked(monkeypatch) -> None:
    _catalog(monkeypatch, [], [("atlas", f"key {SECRET}")])
    assert [row["crew"] for row in models.usable_models()] == [
        {"kind": "agent", "name": "atlas", "description": _SENSITIVE_MASK}
    ]


def test_a_template_whose_name_would_be_masked_is_left_out(monkeypatch) -> None:
    _catalog(monkeypatch, [], [(SECRET, "benign"), ("reviewer", "benign")])
    assert [row["id"] for row in models.usable_models()] == ["reviewer"]


def test_a_bot_whose_name_would_be_masked_is_left_out(monkeypatch) -> None:
    _catalog(monkeypatch, [SECRET, "scout"], [])
    assert [row["id"] for row in models.usable_models()] == ["scout"]


def test_an_ordinary_template_row_is_unchanged(monkeypatch) -> None:
    _catalog(monkeypatch, [], [("reviewer", "reviews pull requests")])
    assert models.usable_models() == [
        {
            "id": "reviewer",
            "object": "model",
            "owned_by": "crew",
            "crew": {"kind": "agent", "name": "reviewer", "description": "reviews pull requests"},
        }
    ]

"""Every model pin a Settings picker writes accepts the provider/model ids it offers.

The chat default, role-model, throttle-fallback, refusal-fallback and knowledge
extraction pickers list the same ``useAvailableModelsQuery()`` names as the
Decisions tier pickers, and OpenCode advertises those names as ``provider/model``. A pin whose PATCH grammar refused the
slash would answer "Could not save this setting" for a model its own picker offered.
Load-time config accepts the same id (``normalize_agent_model`` /
``model_registry.to_provider_id`` pass it through), so the PATCH gate is the only
place that can refuse it.

These run the real ``PATCH /api/config/kirocrew`` handler against a temp
``config.json`` and pin, for each pin:

* a provider-qualified id is stored as sent;
* the widened grammar still refuses malformed segments and command characters;
* the pin shares the tier's pattern, so the two cannot drift apart again.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from dashboard_owner_helpers import as_owner

_BASE_CONFIG = {
    "agents": {"kirocrew": {"kiro_agent": "kirocrew"}},
    "default_agent": "kirocrew",
}

# Every PATCH-editable model pin whose picker lists the advertised model names
# and whose value is checked against the account's entitlement (`validate_fn`).
_MODEL_PINS = (
    "agent.role_models.background",
    "agent.role_models.subagent",
    "agent.role_models.subagent_light",
    "agent.role_models.optimizer",
    "agent.fallback_model",
    "agent.refusal_fallback_model",
)

# The chat default model shares the grammar but has no entitlement `validate_fn`:
# an unknown-but-well-formed id is refused downstream by the backend.
_CHAT_DEFAULT_PIN = "agent.model"

# The knowledge extraction pin takes the same grammar-only spec: its picker lists the
# default harness's models, but the pool's zero-tool workers may run on another
# backend (``llm_pool._get_acp_backend``), so no one catalog can judge it.
_EXTRACTION_PIN = "knowledge.extraction_model"

_GRAMMAR_ONLY_PINS = (_CHAT_DEFAULT_PIN, _EXTRACTION_PIN)

# The wake judge's pin keeps the bare-id grammar: the decision gate scrubs any
# model ``decisions.types.is_model_id`` refuses (it has no ``/``), so a saved
# ``provider/model`` here would be a pin the judge never runs on.
_WAKE_JUDGE_PIN = "decisions.nudge_wake.llm_model"


def _app() -> web.Application:
    from kiro_crew.dashboard.handlers import api_kirocrew_config, api_kirocrew_config_patch

    app = web.Application()
    app.router.add_patch("/api/config/kirocrew", api_kirocrew_config_patch)
    app.router.add_get("/api/config/kirocrew", api_kirocrew_config)
    return as_owner(app)


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(_BASE_CONFIG), encoding="utf-8")
    monkeypatch.setattr("kiro_crew.config.loader.config_path", lambda: path)
    return path


async def _patch(client, path, value):
    return await client.patch("/api/config/kirocrew", json={"path": path, "value": value})


def _stored(config_file, dotted):
    node = json.loads(config_file.read_text(encoding="utf-8"))
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", _MODEL_PINS)
async def test_a_provider_qualified_picker_model_can_be_saved(config_file, pin):
    """The id the picker offered is the id that is stored."""
    model = "example-provider/example-model"
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, pin, model)
        assert resp.status == 200, await resp.text()
    assert _stored(config_file, pin) == model


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", _MODEL_PINS)
@pytest.mark.parametrize("value", ["a; rm -rf /", "provider//model", "/model", "model/"])
async def test_a_pin_refuses_a_value_outside_the_model_id_grammar(config_file, pin, value):
    """Opening the provider/model shape never admits empty segments or commands."""
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, pin, value)
        assert resp.status == 400
    assert _stored(config_file, pin) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", _GRAMMAR_ONLY_PINS)
async def test_a_grammar_only_pin_saves_a_provider_qualified_id(config_file, pin):
    """Settings → Chat and Settings → Knowledge list the same advertised names, so
    their pins save them too."""
    model = "example-provider/example-model"
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, pin, model)
        assert resp.status == 200, await resp.text()
    assert _stored(config_file, pin) == model


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["a; rm -rf /", "provider//model", "/model", "model/"])
@pytest.mark.parametrize("pin", _GRAMMAR_ONLY_PINS)
async def test_a_grammar_only_pin_refuses_a_malformed_id(config_file, pin, value):
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, pin, value)
        assert resp.status == 400
    assert _stored(config_file, pin) is None


# The id Claude Code on Bedrock advertises and the Default Model picker offers: the
# inference profile's ARN, 94 characters, five colons before the slash and a
# context-window suffix.
_BEDROCK_ARN = (
    "arn:aws:bedrock:us-east-1:123456789012:inference-profile/"
    "global.anthropic.claude-fable-5-2[1m]"
)
_BEDROCK_ARNS = (
    _BEDROCK_ARN,
    "arn:aws:bedrock:us-east-1:123456789012:inference-profile/"
    "us.anthropic.claude-sonnet-4-20250514-v1:0",
    "arn:aws:bedrock:eu-central-1:123456789012:application-inference-profile/abc123def456",
    "arn:aws-us-gov:bedrock:us-gov-west-1::foundation-model/"
    "anthropic.claude-3-5-sonnet-20241022-v2:0",
    "arn:aws-cn:bedrock:cn-north-1:123456789012:inference-profile/cn.anthropic.claude-x",
    "arn:aws-eusc:bedrock:eusc-de-east-1:123456789012:inference-profile/eu.anthropic.claude-x",
    "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-v2:1:200k",
)
_ARN_HEAD = "arn:aws:bedrock:us-east-1:123456789012:inference-profile/"
# An ARN of exactly the field's length, so the bound is tested from both sides.
_BEDROCK_ARNS += (_ARN_HEAD + "m" * (256 - len(_ARN_HEAD)),)
# Each breaks ONE rule of the ARN form, so the ARN branch admits nothing else: a
# well-formed head with a bad resource, a bad head with a good resource, a Unicode
# digit where an ASCII one belongs, and an ARN past the field's length.
_NOT_A_BEDROCK_ARN = (
    _ARN_HEAD,
    _ARN_HEAD + "-model",
    _ARN_HEAD + ".model",
    _ARN_HEAD + "a/b",
    _ARN_HEAD + "model[high]",
    _ARN_HEAD + "model[1m][1m]",
    _ARN_HEAD + "model:",
    _ARN_HEAD + "model:0:1:2",
    _ARN_HEAD + "model;id",
    _ARN_HEAD + "model$(id)",
    _ARN_HEAD + "model name",
    _ARN_HEAD + "model[1m]\n",
    _ARN_HEAD + "model[1m] ",
    _ARN_HEAD + "mo\x00del",
    "-" + _BEDROCK_ARN,
    " " + _BEDROCK_ARN,
    "arn:aws:bedrock:us-east-1:12345:inference-profile/model",
    "arn:aws:bedrock:us-east-1:12345678901a:inference-profile/model",
    "arn:aws:bedrock:us-east-1::inference-profile/model",
    "arn:aws:bedrock:us-east-1:123456789012:foundation-model/model",
    "arn:aws:bedrock:us-east-1:123456789012:custom-model/model",
    "arn:aws:bedrock:US-EAST-1:123456789012:inference-profile/model",
    "arn:aws:bedrock::123456789012:inference-profile/model",
    "arn:aws:iam::123456789012:role/model",
    "arn:aws:sagemaker:us-east-1:123456789012:inference-profile/model",
    "arn:gcp:bedrock:us-east-1:123456789012:inference-profile/model",
    "ARN:aws:bedrock:us-east-1:123456789012:inference-profile/model",
    "arn:aws:bedrock:us-east-\u0661:123456789012:inference-profile/model",
    "arn:aws:bedrock:us-east-1:\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668\u0669\u0660\u0661\u0662:inference-profile/model",
    _ARN_HEAD + "m" * 200,
    _ARN_HEAD + "m" * 500,
)
# The bare and qualified branches keep the 64-character bound they had before the
# field grew to fit an ARN.
_OVERLONG_NAMES = ("a" * 65, "provider/" + "m" * 56)
_ALL_MODEL_PINS = (*_MODEL_PINS, *_GRAMMAR_ONLY_PINS)


@pytest.mark.asyncio
@pytest.mark.parametrize("pin", _ALL_MODEL_PINS)
async def test_a_pin_saves_the_bedrock_arn_its_picker_offers(config_file, pin):
    """With the claude backend on Bedrock the picker lists the inference profile's
    ARN; the pin stores it as sent."""
    data = {**_BASE_CONFIG, "agent": {"acp_backend": "claude"}}
    config_file.write_text(json.dumps(data), encoding="utf-8")
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, pin, _BEDROCK_ARN)
        assert resp.status == 200, await resp.text()
    assert _stored(config_file, pin) == _BEDROCK_ARN


@pytest.mark.asyncio
@pytest.mark.parametrize("value", _BEDROCK_ARNS)
async def test_every_bedrock_arn_form_saves(config_file, value):
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, _CHAT_DEFAULT_PIN, value)
        assert resp.status == 200, await resp.text()
    assert _stored(config_file, _CHAT_DEFAULT_PIN) == value


@pytest.mark.asyncio
@pytest.mark.parametrize("value", (*_NOT_A_BEDROCK_ARN, *_OVERLONG_NAMES))
async def test_the_arn_branch_admits_nothing_else(config_file, value):
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, _CHAT_DEFAULT_PIN, value)
        assert resp.status == 400, await resp.text()
    assert _stored(config_file, _CHAT_DEFAULT_PIN) is None


@pytest.mark.asyncio
async def test_the_wake_judge_pin_refuses_a_bedrock_arn(config_file):
    """The judge's gate scrubs any id with a ``/``, so its pin keeps refusing it."""
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, _WAKE_JUDGE_PIN, _BEDROCK_ARN)
        assert resp.status == 400
    assert _stored(config_file, _WAKE_JUDGE_PIN) is None


def _claude_app_advertising(*ids):
    """A PATCH app whose one live provider is a claude session advertising *ids*."""
    from types import SimpleNamespace

    rows = [{"modelId": m, "name": m, "description": ""} for m in ids]
    session = SimpleNamespace(
        client=SimpleNamespace(backend="claude"), available_models=lambda: rows
    )
    app = _app()
    app["state"] = SimpleNamespace(sessions=SimpleNamespace(active_providers=lambda: [session]))
    return app


@pytest.mark.asyncio
async def test_a_validated_pin_judges_the_arn_against_the_live_catalog(config_file):
    """Entitlement reads the ARN as advertised: the one the session lists saves, a
    well-formed ARN the session does not list is refused."""
    other = _ARN_HEAD + "global.anthropic.claude-other-model[1m]"
    data = {**_BASE_CONFIG, "agent": {"acp_backend": "claude"}}
    config_file.write_text(json.dumps(data), encoding="utf-8")
    async with TestClient(TestServer(_claude_app_advertising(_BEDROCK_ARN))) as client:
        resp = await _patch(client, "agent.role_models.subagent", _BEDROCK_ARN)
        assert resp.status == 200, await resp.text()
        resp = await _patch(client, "agent.fallback_model", other)
        assert resp.status == 400
        assert "not available on your account" in await resp.text()
    assert _stored(config_file, "agent.role_models.subagent") == _BEDROCK_ARN
    assert _stored(config_file, "agent.fallback_model") is None


def test_every_model_pin_fits_the_arn():
    """The tier, app and listed pins all take the one field length, so no pin's
    picker offers an ARN its own field cuts off."""
    from kiro_crew.config.sections import DECISION_MODEL_ROUTE_TIERS
    from kiro_crew.dashboard.handlers.core import _APP_MODEL_SPEC, _EDITABLE_CONFIG

    specs = [_EDITABLE_CONFIG[pin] for pin in _ALL_MODEL_PINS] + [
        _EDITABLE_CONFIG[f"decisions.model_route.{tier}"] for tier in DECISION_MODEL_ROUTE_TIERS
    ]
    specs.append(_APP_MODEL_SPEC)
    assert {spec["max_len"] for spec in specs} == {_EDITABLE_CONFIG[_CHAT_DEFAULT_PIN]["max_len"]}
    # The field is as long as the model-name validator lets an ARN be, so a pin
    # and a spawn never disagree on one by length alone.
    from kiro_crew.validation import _QUALIFIED_MODEL_MAX_CHARS

    assert _EDITABLE_CONFIG[_CHAT_DEFAULT_PIN]["max_len"] == _QUALIFIED_MODEL_MAX_CHARS
    assert all(len(arn) <= _EDITABLE_CONFIG[_CHAT_DEFAULT_PIN]["max_len"] for arn in _BEDROCK_ARNS)
    assert _EDITABLE_CONFIG[_WAKE_JUDGE_PIN]["max_len"] < len(_BEDROCK_ARN)


def test_the_name_grammar_a_light_spawn_rechecks_takes_the_saved_arn():
    """``spawn._light_tier`` re-reads ``agent.role_models.subagent_light`` through
    ``_MODEL_NAME_RE`` before a light run; a pin that saved must pass it, or the
    save would be accepted and the run would drop it."""
    from kiro_crew.validation import _MODEL_NAME_RE

    assert all(_MODEL_NAME_RE.fullmatch(arn) for arn in _BEDROCK_ARNS)
    assert not any(_MODEL_NAME_RE.fullmatch(value) for value in _NOT_A_BEDROCK_ARN)


@pytest.mark.parametrize("pin", (*_MODEL_PINS, *_GRAMMAR_ONLY_PINS))
def test_every_model_pin_shares_the_tier_grammar(pin):
    """One pattern for every validated model pin, so a picker cannot offer an id
    that one of its siblings refuses."""
    from kiro_crew.config.sections import DECISION_MODEL_ROUTE_TIERS
    from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

    tier = _EDITABLE_CONFIG[f"decisions.model_route.{DECISION_MODEL_ROUTE_TIERS[0]}"]
    assert _EDITABLE_CONFIG[pin]["pattern"] == tier["pattern"]
    if pin in _MODEL_PINS:
        assert _EDITABLE_CONFIG[pin]["validate_fn"] is tier["validate_fn"]


@pytest.mark.asyncio
async def test_the_extraction_pin_saves_what_its_picker_offers_on_any_harness(config_file):
    """With codex as the default harness the Knowledge picker lists codex ids, while
    the pool's zero-tool workers fall back to Kiro. Neither catalog judges the pin,
    so the id the picker offered saves although the Kiro session does not
    advertise it."""
    from types import SimpleNamespace

    from kiro_crew.dashboard.handlers.core import _EDITABLE_CONFIG

    assert "validate_fn" not in _EDITABLE_CONFIG[_EXTRACTION_PIN]
    assert (
        _EDITABLE_CONFIG[_EXTRACTION_PIN]["max_len"]
        == _EDITABLE_CONFIG[_CHAT_DEFAULT_PIN]["max_len"]
    )
    data = {**_BASE_CONFIG, "agent": {"acp_backend": "codex"}}
    config_file.write_text(json.dumps(data), encoding="utf-8")

    def _session(backend, *ids):
        rows = [{"modelId": m, "name": m, "description": ""} for m in ids]
        return SimpleNamespace(
            client=SimpleNamespace(backend=backend), available_models=lambda: rows
        )

    app = _app()
    kiro = _session("", "auto", "example-kiro-model")
    codex = _session("codex", "example-codex-model")
    app["state"] = SimpleNamespace(sessions=SimpleNamespace(active_providers=lambda: [kiro, codex]))
    async with TestClient(TestServer(app)) as client:
        resp = await _patch(client, _EXTRACTION_PIN, "example-codex-model")
        assert resp.status == 200, await resp.text()
    assert _stored(config_file, _EXTRACTION_PIN) == "example-codex-model"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "model",
    [
        "example-provider/example-model",
        # The 1M-window suffix a Claude session advertises; the judge picker lists it.
        "example-model[1m]",
        "-example-model",
        ".example-model",
    ],
)
async def test_the_wake_judge_pin_refuses_an_id_its_gate_would_scrub(config_file, model):
    """Settings must not show a saved wake-judge pin the judge never runs on."""
    from kiro_crew.decisions.types import is_model_id

    assert not is_model_id(model)
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, _WAKE_JUDGE_PIN, model)
        assert resp.status == 400
    assert _stored(config_file, _WAKE_JUDGE_PIN) is None


@pytest.mark.asyncio
async def test_the_wake_judge_pin_still_saves_a_bare_id(config_file):
    """A bare id passes both the PATCH gate and the decision gate's model check."""
    from kiro_crew.decisions.types import is_model_id

    model = "example-model"
    assert is_model_id(model)
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, _WAKE_JUDGE_PIN, model)
        assert resp.status == 200, await resp.text()
    assert _stored(config_file, _WAKE_JUDGE_PIN) == model


@pytest.mark.asyncio
async def test_the_wake_judge_pin_still_saves_the_inherit_value(config_file):
    """The empty value keeps the judge on the model its agent already resolves."""
    async with TestClient(TestServer(_app())) as client:
        resp = await _patch(client, _WAKE_JUDGE_PIN, "")
        assert resp.status == 200, await resp.text()
    assert _stored(config_file, _WAKE_JUDGE_PIN) == ""


#: Ids a model list may name, and those of them the wake judge's pin refuses at save.
_LISTED_IDS = [
    "example-model",
    "example-model[1m]",
    "example-provider/example-model",
    "-example-model",
    "m" * 65,
]
_JUDGE_REFUSED_IDS = set(_LISTED_IDS) - {"example-model"}


def _assert_marked_as_the_save_refuses(body: list[dict]) -> None:
    assert {row["model_name"] for row in body if row.get("judge_pinnable") is False} == (
        _JUDGE_REFUSED_IDS
    )
    # Marked, not dropped: the chat, tier and role pickers list these rows as before.
    assert [row["model_name"] for row in body] == ["auto", *_LISTED_IDS]
    assert all(
        "judge_pinnable" not in row for row in body if row["model_name"] not in _JUDGE_REFUSED_IDS
    )


@pytest.mark.asyncio
async def test_the_model_list_marks_each_id_the_wake_judge_pin_refuses(config_file, monkeypatch):
    """The Decisions card's judge picker leaves out each ``GET /api/models`` row marked
    ``judge_pinnable: false``, so a row is marked exactly when this pin's save refuses its
    id. A Claude session advertises a ``[1m]`` window variant beside a bare id."""
    from kiro_crew.dashboard.handlers import agents

    refused = set()
    async with TestClient(TestServer(_app())) as client:
        for model in _LISTED_IDS:
            if (await _patch(client, _WAKE_JUDGE_PIN, model)).status != 200:
                refused.add(model)
    assert refused == _JUDGE_REFUSED_IDS

    rows = [{"model_name": "auto"}, *({"model_name": model} for model in _LISTED_IDS)]
    monkeypatch.setattr(agents, "_cc_models", lambda _request, configured_default="": rows)
    monkeypatch.setattr(
        agents.KiroCrewConfig,
        "load",
        staticmethod(lambda: SimpleNamespace(agent=SimpleNamespace(acp_backend="", model=""))),
    )
    app = web.Application()
    app.router.add_get("/api/models", agents.api_models)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/models", params={"backend": "claude"})
        assert resp.status == 200, await resp.text()
        body = await resp.json()

    _assert_marked_as_the_save_refuses(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["advertised", "cached catalog", "cold catalog"])
async def test_every_model_list_return_marks_the_same_rows(source, monkeypatch):
    """Not only Claude's list: an advertised-selection harness's list, and kiro-cli's
    catalog served from the cache or from the fetch a cold request waits for, each mark
    the rows the wake judge's pin refuses."""
    from kiro_crew.dashboard.handlers import agents

    rows = [{"model_name": "auto"}, *({"model_name": model} for model in _LISTED_IDS)]
    monkeypatch.setattr(
        agents.KiroCrewConfig,
        "load",
        staticmethod(lambda: SimpleNamespace(agent=SimpleNamespace(acp_backend="", model=""))),
    )
    if source == "advertised":
        backend = "codex"
        monkeypatch.setattr(
            agents,
            "_advertised_backend_models",
            lambda _request, _backend, configured_default="": rows,
        )
    else:
        backend = "kiro"

        async def _ready(_request) -> bool:
            return True

        async def _no_block(_request) -> None:
            return None

        async def _all_entitled(_request, models: list[dict]) -> list[dict]:
            return models

        def _fetched(*_args, **_kwargs) -> "asyncio.Future[list[dict]]":
            # The shared catalog fetch, already landed: no kiro-cli spawn.
            fetched: asyncio.Future[list[dict]] = asyncio.get_running_loop().create_future()
            fetched.set_result([dict(row) for row in rows])
            return fetched

        monkeypatch.setattr(agents, "kiro_latched_ready", _ready)
        monkeypatch.setattr(agents, "reject_if_kiro_unverified", _no_block)
        monkeypatch.setattr(agents, "_entitled_kiro_models", _all_entitled)
        monkeypatch.setattr(agents, "_shared_catalog_fetch", _fetched)
        monkeypatch.setattr(agents._catalog_cache, "failure", None)
        monkeypatch.setattr(agents._catalog_cache, "task", None)
        # A stale cached catalog is still served at once (its refresh runs behind the reply).
        monkeypatch.setattr(agents._catalog_cache, "fetched_at", 0.0)
        monkeypatch.setattr(
            agents._catalog_cache, "models", rows if source == "cached catalog" else None
        )
    app = web.Application()
    app["state"] = SimpleNamespace(sessions=SimpleNamespace(active_providers=lambda: []))
    app.router.add_get("/api/models", agents.api_models)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/api/models", params={"backend": backend})
        assert resp.status == 200, await resp.text()
        body = await resp.json()

    _assert_marked_as_the_save_refuses(body)


def test_a_kas_picker_row_carries_the_same_mark():
    """The KAS lists build each row through ``_picker_row``, so the mark is made there."""
    from kiro_crew.dashboard.handlers.models_kas_bundle import _picker_row

    assert _picker_row({"model_name": "example-model[1m]"}).get("judge_pinnable") is False
    assert "judge_pinnable" not in _picker_row({"model_name": "example-model"})

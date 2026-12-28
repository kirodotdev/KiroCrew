"""The browser line beside the main switch says what the backend then sends.

``consent.browser_sends`` is asked BEFORE the owner turns Decisions on, for the address
the config names. Every case below writes the record through ``consent.save_enabled``,
reads the prediction, turns the switch on the way the card does, and holds the prediction
against the readers the gate asks for one request with a screenshot and one without.
"""

from __future__ import annotations

import json
from itertools import product
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.decisions import consent, gate, local_models

HOSTED = "https://api.typesafe.ai/v1/systemone"
CUSTOM = "https://decision-model.invalid/v1/systemone"
SAGEMAKER = "sagemaker://decisions?region=us-west-2"
PRESET = local_models.LOCAL_MODELS[0]
LOCAL = local_models.endpoint_for(PRESET.default_port)

#: The address the config names, and the model beside it.
MODELS = {HOSTED: "", CUSTOM: "", SAGEMAKER: "", LOCAL: PRESET.model}
ENDPOINTS = sorted(MODELS)
#: What the owner recorded for a browser switch: nothing, a yes or a no.
CHOICES = (None, True, False)
#: The record when the card is opened: never touched, turned off again, on for this
#: address, or on for another one.
STARTS = ("new", "off", "on", "moved")


@pytest.fixture
def keystone(tmp_path, monkeypatch):
    path = tmp_path / "decisions_consent.json"
    monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)
    return path


def _config(endpoint: str, share: int = 100, judge: str = "auto") -> SimpleNamespace:
    provider = SimpleNamespace(endpoint=endpoint, model=MODELS[endpoint])
    nudge_wake = SimpleNamespace(provider=judge)
    return SimpleNamespace(
        decisions=SimpleNamespace(provider=provider, bucket=share, nudge_wake=nudge_wake)
    )


def _record(start: str, endpoint: str, browser: object, images: object) -> None:
    """The owner's answers as the card records them, and the state the switch is left in."""
    if start == "new":
        return
    other = CUSTOM if endpoint == HOSTED else HOSTED
    chosen = {"browser": browser, "browser_images": images}
    consent.save_enabled(
        True,
        endpoint=other if start == "moved" else endpoint,
        **{key: value for key, value in chosen.items() if value is not None},
    )
    if start == "off":
        consent.save_enabled(False, endpoint=endpoint)


def _turned_on(endpoint: str) -> dict:
    """The record once Decisions is on for *endpoint*: the card's own off, then on."""
    if not consent.permits(endpoint):
        if consent.is_enabled():
            consent.save_enabled(False, endpoint=endpoint)
        consent.save_enabled(True, endpoint=endpoint)
    assert consent.permits(endpoint)
    return consent.load_state()


@pytest.mark.parametrize(
    ("start", "endpoint", "browser", "images"),
    [
        case
        for case in product(STARTS, ENDPOINTS, CHOICES, CHOICES)
        if case[0] != "new" or case[2:] == (None, None)
    ],
)
def test_the_prediction_is_what_the_gate_then_allows(keystone, start, endpoint, browser, images):
    _record(start, endpoint, browser, images)
    takes = gate.provider_supports(frozenset({"image"}), _config(endpoint))
    said = consent.browser_sends(consent.load_state(), endpoint, takes_images=takes)

    state = _turned_on(endpoint)
    outlines = gate._scope_consented("browser.step", state)
    screenshots = outlines and takes and gate._request_scopes_consented(("browser_images",), state)
    assert said == {"outlines": outlines, "screenshots": screenshots}


def test_the_cases_cover_each_answer(keystone):
    """Both, outlines alone and neither all occur, and a SageMaker address starts without."""

    def said(endpoint: str, state: dict) -> tuple[bool, bool]:
        takes = gate.provider_supports(frozenset({"image"}), _config(endpoint))
        return tuple(consent.browser_sends(state, endpoint, takes_images=takes).values())

    assert said(HOSTED, {}) == (True, True)
    assert said(LOCAL, {}) == (True, False), "a local preset reads no images"
    assert said(SAGEMAKER, {}) == (True, False), "no yes is recorded"
    assert said(HOSTED, {"browser_images": False}) == (True, False)
    assert said(HOSTED, {"browser": False}) == (False, False)
    on = {"enabled": True, "endpoint": SAGEMAKER, "browser_images": True}
    assert said(SAGEMAKER, on) == (True, True)


@pytest.mark.parametrize(
    ("record", "lapsed"),
    [
        ({}, ()),
        ({"memory_text": False, "nudge_evidence": False}, ()),
        ({"memory_text": "true", "nudge_evidence": 1}, ()),
        ({"memory_text": True, "nudge_evidence": False}, ("memory_text",)),
        ({"memory_text": False, "nudge_evidence": True}, ("nudge_evidence",)),
        ({"memory_text": True, "nudge_evidence": True}, ("nudge_evidence", "memory_text")),
        ({"memory_text_with_site_notes": True}, ()),
    ],
)
def test_a_lapsed_grant_is_named_and_grants_nothing(keystone, record, lapsed):
    keystone.write_text(
        json.dumps({"enabled": True, "endpoint": HOSTED, **record}), encoding="utf-8"
    )
    assert sorted(consent.lapsed_scopes()) == sorted(lapsed)
    for scope in lapsed:
        assert getattr(consent, f"consented_{scope}")() is False


def _live(monkeypatch, *configs) -> None:
    """The live config: each read gets the next one, and the last one stays."""
    left = list(configs)

    def _next(*_a):
        return left.pop(0) if len(left) > 1 else left[0]

    monkeypatch.setattr("kiro_crew.config.live.snapshot", _next)
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", _next)


@pytest.mark.asyncio
@pytest.mark.parametrize("before", ENDPOINTS)
@pytest.mark.parametrize("verb", ["get", "put"])
async def test_one_answer_is_about_one_provider(keystone, monkeypatch, verb, before):
    """The provider, the share and the judge change right after the first read of the config."""
    import kiro_crew.dashboard.handlers as handlers_pkg
    from kiro_crew.dashboard.handlers import decisions as handler

    monkeypatch.setattr(handlers_pkg, "sel", MagicMock())
    monkeypatch.setattr(
        "kiro_crew.decisions.capability.is_decisions_denied",
        lambda *_a, local=False, **_kw: local,
    )
    after = CUSTOM if before == LOCAL else LOCAL
    first, second = _config(before, 100, "auto"), _config(after, 0, "llm")

    async def ask(*configs):
        keystone.unlink(missing_ok=True)
        consent.save_enabled(True, endpoint=before, compaction=True, nudge_evidence=True)
        _live(monkeypatch, *configs)
        request = _request()
        request.json = AsyncMock(return_value={"compaction": False})
        return json.loads((await getattr(handler, f"api_decisions_consent_{verb}")(request)).text)

    settled = await ask(first)
    assert settled["configured_endpoint"] == before
    assert await ask(first, second) == settled
    assert await ask(second) != settled


def _request() -> MagicMock:
    """A request shaped like a dashboard owner's call to the consent route."""
    request = MagicMock()
    request.path = "/api/decisions/consent"
    store = {"app": "", "user": "owner-1"}
    request.get = lambda key, default=None: store.get(key, default)
    request.__contains__ = lambda _self, key: key in store
    request.__getitem__ = lambda _self, key: store[key]
    state = MagicMock()
    state.owner_id = "owner-1"
    request.app = {"state": state}
    request.json = AsyncMock(return_value={})
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint", "record", "sends", "lapsed"),
    [
        (HOSTED, {}, (True, True), []),
        (HOSTED, {"memory_text": True}, (True, True), ["memory_text"]),
        (HOSTED, {"browser_images": False}, (True, False), []),
        (SAGEMAKER, {}, (True, False), []),
        (SAGEMAKER, {"browser": False}, (False, False), []),
    ],
)
async def test_the_get_reports_both(keystone, monkeypatch, endpoint, record, sends, lapsed):
    import kiro_crew.dashboard.handlers as handlers_pkg
    from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_get

    monkeypatch.setattr(handlers_pkg, "sel", MagicMock())
    monkeypatch.setattr(gate, "configured_endpoint", lambda *_a, **_kw: endpoint)
    monkeypatch.setattr(
        "kiro_crew.decisions.capability.is_decisions_denied", lambda *_a, **_kw: False
    )
    keystone.write_text(json.dumps(record), encoding="utf-8")
    body = json.loads((await api_decisions_consent_get(_request())).text)
    assert body["browser_sends"] == dict(zip(("outlines", "screenshots"), sends))
    assert body["lapsed_scopes"] == lapsed

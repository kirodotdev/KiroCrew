"""The ``decision_models`` platform seam: an edition adds an entry to the Decision model list.

An edition registers ``DecisionModelEntry`` values on its platform context. These
tests install a real registry, a REAL policy where one is named, and run the real
routes and the real gate; only SEL, the local runtime and the decision log are faked.

Pinned here:

* with nothing registered the provider read, the provider write, the id list and the
  gate answer as they did before the seam existed;
* boot refuses an entry whose id is a built-in model's, a duplicate or not a slug;
* the list shows an entry by its check's answer, one of three states: offered, not
  available and shown (a reason line and at most one action), or hidden. A check
  that raises, is slow or answers nonsense reads as hidden;
* the check runs on the provider GET and on the PUT that picks that entry, never for
  a decision and never at registration;
* picking is owner-only, audited, held to the fleet policy, writes no body field, and
  carries no consent from another model; a pick that is refused keeps the model in use;
* a picked entry that is not available is sent nothing, is listed as saved and not
  available, and can be cleared; a later offered answer lifts the stop with no restart;
* in a fresh process, with no check run yet, the pick stands and the entry's provider
  is the gate: when it refuses by raising, nothing is sent, the decision is ``None``
  (the caller's built-in rule) and the log line carries no decision text.
"""

from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import decision_models
from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT as HOSTED
from kiro_crew.config.sections import DecisionProviderConfig, DecisionsConfig
from kiro_crew.decisions import capability, consent
from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions import local_models
from kiro_crew.decisions import provider as provider_mod
from kiro_crew.decisions.types import Answer, Choice
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.platform.defaults import DefaultDecisionModelRegistry
from kiro_crew.platform.interfaces import (
    DECISION_MODEL_FIRST,
    DECISION_MODEL_HIDDEN,
    DECISION_MODEL_OFFERED,
    DECISION_MODEL_UNAVAILABLE,
    PROVIDER_ACTION_LOGIN,
    DecisionCall,
    DecisionModelEntry,
    DecisionModelOffer,
    DecisionRefused,
    ProviderAction,
)
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

POINT = "skills.select"
QUESTIONS = [Choice(id="verdict", prompt="Which skill?", options=["NONE", "DUP"])]
#: Text a decision would send. No log line and no refusal may carry it.
SECRET_STATE = "the owner's message about project heron"
ACME = "edition://acme"
ACME_HOST = "decide.acme.example"

OFFERED = DecisionModelOffer(DECISION_MODEL_OFFERED)
HIDDEN = DecisionModelOffer(DECISION_MODEL_HIDDEN)
SIGN_IN = DecisionModelOffer(
    DECISION_MODEL_UNAVAILABLE,
    reason="Sign in to Acme to use this model.",
    action=ProviderAction(kind=PROVIDER_ACTION_LOGIN, label="Sign in to Acme"),
)

#: Every key ``GET /api/decisions/provider`` answered before the seam existed.
PRE_SEAM_KEYS = {
    "presets",
    "runtime",
    "active",
    "configured_endpoint",
    "loopback",
    "hosted_permitted",
    "local_permitted",
    "sagemaker",
    "sagemaker_available",
    "sagemaker_permitted",
    "configured_refused",
    "provider_permitted",
    "still_sending",
    "host_glibc",
}
BUILTIN_IDS = ("jev", *(m.id for m in local_models.LOCAL_MODELS), "sagemaker")
#: The refusal a body that names no model the route knows got before the seam.
INVALID_BODY_ERROR = (
    'body must be {"preset": "jev"}, {"preset": "none"}, {"preset": <local id>}'
    ' or {"preset": "sagemaker", "endpoint_name", "region"[, "profile"]}'
)


class _Check:
    """An entry's ``check``: answers what the test set, and counts its calls."""

    def __init__(self, offer: object = OFFERED) -> None:
        self.offer = offer
        self.calls = 0
        self.raises: BaseException | None = None
        self.hangs = False

    async def __call__(self) -> object:
        self.calls += 1
        if self.raises is not None:
            raise self.raises
        if self.hangs:
            await asyncio.Event().wait()
        return self.offer


class Broken(Exception):
    """A real failure of an entry's provider: not a refusal."""


class _Oracle:
    """An entry's provider: answers, refuses or fails, and records each ask.

    ``ask`` takes the ``call=`` keyword core passes to an entry's provider alone.
    """

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.asked: list[DecisionCall] = []
        self.built: list[tuple] = []
        self.refuses = False
        #: The reason a refusal gives. A test sets text that is not a slug to show
        #: the gate does not write it.
        self.reason: object = "signed-out"
        self.fails = False

    def factory(self, provider_config, model):
        self.built.append((provider_config, model))
        return self

    async def ask(self, state, questions, *, call):
        self.asked.append(call)
        if self.refuses:
            raise DecisionRefused(self.reason)  # type: ignore[arg-type]
        if self.fails:
            # The message quotes the request on purpose: the gate must not log it.
            raise Broken(f"could not answer {state!r}")
        self.calls.append((state, questions))
        return {q.id: Answer(id=q.id, value="DUP", p=0.9, confidence=0.9) for q in questions}


class _BuiltInClient:
    """Stands in for a built-in client. Its ``ask`` takes the two arguments every
    built-in provider gets: a ``call=`` keyword would be a ``TypeError`` here."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.built: list = []

    def factory(self, provider_config):
        self.built.append(provider_config)
        return self

    async def ask(self, state, questions):
        self.calls.append((state, questions))
        return {q.id: Answer(id=q.id, value="DUP", p=0.9, confidence=0.9) for q in questions}


def _entry(entry_id: object = "acme", **overrides) -> DecisionModelEntry:
    name = entry_id if isinstance(entry_id, str) and entry_id.isalnum() else "acme"
    fields = {
        "id": entry_id,
        "label": f"{name.title()} decision model",
        "description": f"The {name} model, hosted by its vendor.",
        "consent_text": f"Decision text is sent to {name}'s service.",
        "policy_endpoint": f"https://decide.{name}.example/v1",
        "model": f"{name}-decider-1",
        "provider": _Oracle().factory,
        "check": _Check(),
    }
    fields.update(overrides)
    return DecisionModelEntry(**fields)


class _Registry:
    def __init__(self, *entries) -> None:
        self._entries = tuple(entries)

    def entries(self):
        return self._entries


# Each test starts as a fresh process does, with no entry's check answered: the suite
# conftest clears ``decision_models._offers`` around every test
# (``conftest_resets_decisions._forget_decision_model_offers``).


def _stand_in(monkeypatch) -> SimpleNamespace:
    """The test's one stand-in context. ``current_context()`` answers it, for the
    policy reads and for the host rule alike; the real function is kept on it."""
    from kiro_crew.platform import context as pc

    ctx = getattr(pc.current_context, "stand_in", None)
    if ctx is None:
        ctx = SimpleNamespace(governance=None)

        def current_context() -> SimpleNamespace:
            return ctx

        current_context.stand_in = ctx  # type: ignore[attr-defined]
        current_context.real = pc.current_context  # type: ignore[attr-defined]
        monkeypatch.setattr(pc, "current_context", current_context)
    return ctx


def _install(monkeypatch, *entries) -> None:
    """Install a context whose ``decision_models`` registers *entries*.

    Both reads answer it: the peek the list uses and the full read the host rule uses.
    """
    ctx = _stand_in(monkeypatch)
    ctx.decision_models = _Registry(*entries)
    monkeypatch.setattr(decision_models, "installed_context", lambda: ctx)


def _install_policy(monkeypatch, decisions: dict | None) -> None:
    """Install a ceiling whose ``capabilities.decisions`` is *decisions* (None: no policy)."""
    from kiro_crew.platform.governance import parse_policy

    ceiling = None
    if decisions is not None:
        ceiling = parse_policy(
            {
                "version": 1,
                "boot": {"fail_closed": True},
                "capabilities": {"decisions": decisions},
            }
        )
    _stand_in(monkeypatch).governance = ceiling


@pytest.fixture(autouse=True)
def no_policy(_floor_monkeypatch):
    """No fleet policy unless a test installs one."""
    _install_policy(_floor_monkeypatch, None)


@pytest.fixture(autouse=True)
def sel_rows(_floor_monkeypatch):
    """Every ``governance_decision`` row the probes write, as dicts."""
    import kiro_crew.sel as sel_mod

    fake = MagicMock()
    _floor_monkeypatch.setattr(sel_mod, "sel", lambda: fake)
    _floor_monkeypatch.setattr(gate_mod, "_capability_denied_warned", False)

    def _rows() -> list[dict]:
        return [c.kwargs for c in fake.log_governance_decision.call_args_list]

    return _rows


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch):
    """Every API access row the routes write, as dicts."""
    import kiro_crew.dashboard.handlers as handlers_pkg

    rows: list[dict] = []
    fake = MagicMock()
    fake.log_api_access = lambda **kw: rows.append(kw)
    _floor_monkeypatch.setattr(handlers_pkg, "sel", lambda: fake)
    return rows


@pytest.fixture(autouse=True)
def keystone(tmp_path, _floor_monkeypatch):
    """A real keystone under *tmp_path*; returns a setter (None removes it)."""
    path = tmp_path / "decisions_consent.json"
    _floor_monkeypatch.setattr("kiro_crew.config.loader.decisions_consent_path", lambda: path)

    def _set(enabled: bool | None, endpoint: str = HOSTED) -> None:
        if enabled is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(json.dumps({"enabled": enabled, "endpoint": endpoint}), "utf-8")

    _set.path = path  # type: ignore[attr-defined]
    return _set


@pytest.fixture(autouse=True)
def runtime(_floor_monkeypatch):
    """No local model server may start; the route's runtime calls are recorded."""
    from kiro_crew.decisions import local_runtime

    calls: list = []
    fake = MagicMock()
    fake.status = lambda: {
        "preset": "",
        "state": "idle",
        "port": 0,
        "bytes_done": 0,
        "bytes_total": 0,
        "error": "",
    }
    fake.installed_ids = lambda: []
    fake.activate = lambda m, port: calls.append(("activate", m.id))
    fake.deactivate = lambda **_: calls.append(("deactivate",))
    _floor_monkeypatch.setattr(local_runtime, "get_runtime", lambda: fake)
    return calls


@pytest.fixture(autouse=True)
def decision_rows(_floor_monkeypatch):
    """Every row the gate would append to the decision log.

    The gate hands the append to a worker thread and waits ``_LOG_BUDGET_SECS``
    (50 ms) for it. A test here reads the rows right after ``decide`` returns, so
    the wait is lifted to a lost-run bound: on a loaded runner the thread can
    start later than 50 ms, and the row would land after the assertion.
    """
    rows: list[dict] = []

    def _append(row, **_kw):
        rows.append(row)
        return True

    _floor_monkeypatch.setattr("kiro_crew.decisions.log.append", _append)
    _floor_monkeypatch.setattr(gate_mod, "_LOG_BUDGET_SECS", FALLBACK_TIMEOUT_SECS)
    return rows


@pytest.fixture
def hosted_oracle(monkeypatch):
    """The built-in System One client, replaced: records whether anything was sent."""
    import kiro_crew.decisions.impl_systemone as impl_mod

    fake = _BuiltInClient()
    monkeypatch.setattr(impl_mod, "SystemOneProvider", lambda provider: fake.factory(provider))
    return fake


def _request(*, app: str = "", user: str = "owner-1", body=None):
    """A request shaped like a real DASHBOARD OWNER call (see test_decisions_consent.py)."""
    req = MagicMock()
    req.path = "/api/decisions/provider"
    store = {"app": app, "user": user}
    req.get = lambda key, default=None: store.get(key, default)
    req.__contains__ = lambda _self, key: key in store
    req.__getitem__ = lambda _self, key: store[key]
    state = MagicMock()
    state.owner_id = "owner-1"
    req.app = {"state": state}
    req.json = AsyncMock(return_value=body if body is not None else {})
    return req


def _provider_config() -> dict:
    from kiro_crew.config.loader import config_path

    path = config_path()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return data.get("decisions", {}).get("provider", {})


async def _get(**kw) -> dict:
    from kiro_crew.dashboard.handlers.decisions import api_decisions_provider_get

    return json.loads((await api_decisions_provider_get(_request(**kw))).text)


async def _put(body, **kw) -> tuple[int, dict]:
    from kiro_crew.dashboard.handlers.decisions import api_decisions_provider_put

    resp = await api_decisions_provider_put(_request(body=body, **kw))
    return resp.status, json.loads(resp.text)


def _apply_live(monkeypatch) -> None:
    """The live snapshot says what config.json says now.

    The consent handler reads the endpoint from the live snapshot alone, and no
    config watcher runs in a test, so a provider write is carried over by hand.
    """
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig, _invalidate_config_cache

    _invalidate_config_cache()
    cfg = KiroCrewConfig.load()
    monkeypatch.setattr(live, "snapshot", lambda: cfg)


def _write_config_endpoint(endpoint: str) -> None:
    from kiro_crew.config.loader import config_path, update_config_locked

    def _mutate(data: dict) -> dict:
        data.setdefault("decisions", {})["provider"] = {"endpoint": endpoint}
        return data

    update_config_locked(config_path(), mutate=_mutate)


async def _consent_put(body) -> tuple[int, dict]:
    from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

    resp = await api_decisions_consent_put(_request(body=body))
    return resp.status, json.loads(resp.text)


async def _consent_get() -> dict:
    from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_get

    return json.loads((await api_decisions_consent_get(_request())).text)


def _config(endpoint: str = "", model: str | None = None):
    kwargs: dict = {"timeout_ms": 1000}
    if endpoint:
        kwargs["endpoint"] = endpoint
    if model is not None:
        kwargs["model"] = model
    return SimpleNamespace(
        decisions=DecisionsConfig(bucket=100, provider=DecisionProviderConfig(**kwargs))
    )


async def _decide(config, state: str = SECRET_STATE) -> object:
    return await gate_mod.decide(POINT, state, QUESTIONS, config=config)


def _rows_by_id(payload: dict) -> dict:
    return {row["id"]: row for row in payload.get("entries", [])}


# ---------------------------------------------------------------------------
# Nothing registered: the core is what it was
# ---------------------------------------------------------------------------


class TestNothingRegisteredIsUnchanged:
    """No context at all and the default registry answer byte for byte the same."""

    @pytest.fixture(params=["no_context", "default_registry"])
    def standalone(self, request, monkeypatch):
        if request.param == "default_registry":
            ctx = SimpleNamespace(decision_models=DefaultDecisionModelRegistry())
            monkeypatch.setattr(decision_models, "installed_context", lambda: ctx)
        else:
            monkeypatch.setattr(decision_models, "installed_context", lambda: None)

    def test_the_default_registry_registers_nothing(self):
        assert DefaultDecisionModelRegistry().entries() == ()

    def test_the_reserved_ids_are_the_ones_the_decisions_package_names(self):
        """Boot reads the ids an entry may not take from ``decision_models`` itself, so
        it loads no decision gate. The spelled set is held to the package's own."""
        assert decision_models.RESERVED_IDS == frozenset(capability.reserved_provider_ids())

    @pytest.mark.asyncio
    async def test_the_get_reply_has_the_keys_and_models_it_had(self, standalone):
        payload = await _get()
        assert set(payload) == PRE_SEAM_KEYS
        assert tuple(payload["provider_permitted"]) == BUILTIN_IDS
        assert payload["active"] == "jev"

    @pytest.mark.asyncio
    async def test_the_get_reply_is_the_same_with_and_without_a_context(self, monkeypatch):
        monkeypatch.setattr(decision_models, "installed_context", lambda: None)
        bare = await _get()
        ctx = SimpleNamespace(decision_models=DefaultDecisionModelRegistry())
        monkeypatch.setattr(decision_models, "installed_context", lambda: ctx)
        assert await _get() == bare

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"preset": "acme"},
            {"preset": "edition://acme"},
            {"preset": "acme", "endpoint": "https://evil.example"},
            {"preset": ""},
            {"preset": None},
        ],
        ids=["an-entry-id", "an-entry-address", "an-endpoint", "empty", "null"],
    )
    async def test_an_id_nobody_registered_is_still_a_400_with_the_same_words(
        self, standalone, body, audit
    ):
        status, payload = await _put(body)
        assert status == 400
        assert payload == {"error": INVALID_BODY_ERROR, "code": "decisions_provider_invalid_body"}
        assert _provider_config() == {}
        row = [r for r in audit if r["operation"] == "decisions_provider_put"][-1]
        assert (row["outcome"], row["error"]) == ("denied", "invalid_body")

    def test_the_allow_list_ids_are_the_built_in_ones(self, standalone):
        assert capability.provider_ids() == BUILTIN_IDS

    def test_the_built_in_addresses_keep_their_ids_and_providers(self, standalone):
        assert capability.provider_id(HOSTED, "jev-latest") == "jev"
        assert capability.provider_id("https://proxy.example/v1/systemone", "x") is None
        spec = provider_mod.select(provider_mod.LANE_ENDPOINT, endpoint=HOSTED, model="")
        assert spec.id == provider_mod.PROVIDER_HOSTED
        assert decision_models.blocks(HOSTED) is False
        assert decision_models.blocks("https://proxy.example/v1/systemone") is False

    @pytest.mark.asyncio
    async def test_the_hosted_model_still_answers(self, standalone, keystone, hosted_oracle):
        keystone(True)
        assert await _decide(_config()) is not None
        assert len(hosted_oracle.calls) == 1


# ---------------------------------------------------------------------------
# Registration: boot refuses what the picker could not list safely
# ---------------------------------------------------------------------------


class TestBootValidation:
    def test_two_entries_register(self):
        decision_models.validate_registry(_Registry(_entry("acme"), _entry("zeta")))

    def test_a_duplicate_id_is_refused(self):
        with pytest.raises(PlatformCompositionError, match="registered twice"):
            decision_models.validate_registry(_Registry(_entry("acme"), _entry("acme")))

    @pytest.mark.parametrize(
        "entry_id", ["jev", "none", "sagemaker", "custom", "clef", *BUILTIN_IDS[1:-1]]
    )
    def test_an_id_that_is_a_built_in_model_is_refused(self, entry_id):
        with pytest.raises(PlatformCompositionError, match="built-in decision model"):
            decision_models.validate_registry(_Registry(_entry(entry_id)))

    @pytest.mark.parametrize(
        "entry_id",
        ["Acme", "acme model", "", "-acme", "acme_1", "a" * 33, "acme\n", "jev\u200d", 7, None],
    )
    def test_an_id_that_is_not_a_slug_is_refused(self, entry_id):
        with pytest.raises(PlatformCompositionError, match="not usable"):
            decision_models.validate_registry(_Registry(_entry(entry_id)))

    @pytest.mark.parametrize(
        ("overrides", "words"),
        [
            ({"label": ""}, "no label"),
            ({"description": "   "}, "no description"),
            ({"consent_text": None}, "no consent_text"),
            ({"policy_endpoint": "http://decide.acme.example"}, "policy_endpoint"),
            ({"policy_endpoint": "https://"}, "policy_endpoint"),
            ({"policy_endpoint": "https://user:pw@decide.acme.example"}, "policy_endpoint"),
            ({"policy_endpoint": "decide.acme.example"}, "policy_endpoint"),
            ({"model": ""}, "model id"),
            ({"model": "acme model"}, "model id"),
            ({"position": "top"}, "position"),
            ({"timeout_ms": 0}, "timeout_ms"),
            ({"timeout_ms": True}, "timeout_ms"),
            ({"timeout_ms": 5001}, "timeout_ms"),
            ({"provider": None}, "provider is not callable"),
            ({"check": "offered"}, "check is not callable"),
        ],
    )
    def test_an_entry_the_list_could_not_show_or_govern_is_refused(self, overrides, words):
        with pytest.raises(PlatformCompositionError, match=words):
            decision_models.validate_registry(_Registry(_entry(**overrides)))

    @pytest.mark.parametrize(
        "model",
        ["vendor.model-v1:0", "vendor/model-v1", "acme:latest", "a" * 65, "-acme", 7, None],
        ids=["colon", "slash", "colon-tag", "65-characters", "leading-dash", "number", "none"],
    )
    def test_a_model_id_the_gates_scrub_would_refuse_is_refused_at_boot(self, model):
        """An id that boot took and the scrub refused could be picked and consented
        to, and every decision with it would end as a scrubbed model."""
        assert gate_mod.scrub_reason({}, [], model=model) == gate_mod.ERROR_SCRUBBED_MODEL
        with pytest.raises(PlatformCompositionError, match="model id"):
            decision_models.validate_registry(_Registry(_entry(model=model)))

    @pytest.mark.parametrize("model", ["acme-decider-1", "vendor.model_v1", "Z9", "a" * 64])
    def test_a_model_id_the_gates_scrub_takes_registers(self, model):
        assert gate_mod.is_model_id(model)
        decision_models.validate_registry(_Registry(_entry(model=model)))

    def test_boot_and_the_scrub_read_one_rule_for_a_model_id(self):
        """One object, not two patterns kept equal by hand."""
        from kiro_crew import decision_model_id
        from kiro_crew.decisions import types as types_mod

        assert decision_models.is_model_id is decision_model_id.is_model_id
        assert types_mod.is_model_id is decision_model_id.is_model_id
        assert types_mod.MODEL_ID_RE is decision_model_id.MODEL_ID_RE
        assert gate_mod.is_model_id is decision_model_id.is_model_id

    def test_a_registry_that_cannot_be_read_is_refused(self):
        class _Broken:
            def entries(self):
                raise RuntimeError("boom")

        with pytest.raises(PlatformCompositionError, match="could not be read"):
            decision_models.validate_registry(_Broken())

    def test_boot_validates_the_composed_registry(self, monkeypatch):
        """``_composed_and_checked`` runs the validation on the final context."""
        import dataclasses

        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.platform import bootstrap as bootstrap_mod

        ctx = bootstrap_mod.build_default_context(KiroCrewConfig())
        assert isinstance(ctx.decision_models, DefaultDecisionModelRegistry)
        bad = dataclasses.replace(ctx, decision_models=_Registry(_entry("jev")))
        monkeypatch.setattr(bootstrap_mod, "build_default_context", lambda *a, **k: bad)
        with pytest.raises(PlatformCompositionError, match="built-in decision model"):
            bootstrap_mod._composed_and_checked(KiroCrewConfig())

    def test_a_colliding_id_that_appears_after_boot_is_not_listed(self, monkeypatch):
        _install(monkeypatch, _entry("jev"), _entry("acme"), _entry("acme"))
        assert [e.id for e in decision_models.registered()] == ["acme"]
        assert capability.provider_id(HOSTED, "jev-latest") == "jev"

    def test_registration_runs_no_check(self, monkeypatch):
        check = _Check()
        decision_models.validate_registry(_Registry(_entry(check=check)))
        _install(monkeypatch, _entry(check=check))
        decision_models.registered()
        assert check.calls == 0


# ---------------------------------------------------------------------------
# The list: three states, asked on the GET
# ---------------------------------------------------------------------------


class TestTheList:
    @pytest.mark.asyncio
    async def test_two_offered_entries_are_listed_in_their_places(self, monkeypatch):
        first = _entry("acme", position=DECISION_MODEL_FIRST)
        last = _entry("zeta")
        _install(monkeypatch, first, last)
        payload = await _get()
        assert set(payload) == PRE_SEAM_KEYS | {"entries"}
        assert payload["entries"] == [
            {
                "id": "acme",
                "label": "Acme decision model",
                "description": "The acme model, hosted by its vendor.",
                "consent_text": "Decision text is sent to acme's service.",
                "position": "first",
                "available": True,
                "reason": "",
                "action": None,
            },
            {
                "id": "zeta",
                "label": "Zeta decision model",
                "description": "The zeta model, hosted by its vendor.",
                "consent_text": "Decision text is sent to zeta's service.",
                "position": "last",
                "available": True,
                "reason": "",
                "action": None,
            },
        ]
        assert tuple(payload["provider_permitted"]) == (*BUILTIN_IDS, "acme", "zeta")
        assert payload["provider_permitted"]["acme"] is True
        assert payload["active"] == "jev", "listing an entry picks nothing"
        assert capability.provider_ids() == (*BUILTIN_IDS, "acme", "zeta")

    @pytest.mark.asyncio
    async def test_each_of_the_three_states(self, monkeypatch):
        _install(
            monkeypatch,
            _entry("offered"),
            _entry("signin", check=_Check(SIGN_IN)),
            _entry("hidden", check=_Check(HIDDEN)),
        )
        payload = await _get()
        rows = _rows_by_id(payload)
        assert set(rows) == {"offered", "signin"}
        assert rows["offered"]["available"] is True
        assert rows["signin"] == {
            "id": "signin",
            "label": "Signin decision model",
            "description": "The signin model, hosted by its vendor.",
            "consent_text": "Decision text is sent to signin's service.",
            "position": "last",
            "available": False,
            "reason": "Sign in to Acme to use this model.",
            "action": {"kind": "login", "label": "Sign in to Acme"},
        }
        # A hidden entry does not show at all: not as a row, not as a policy answer.
        assert "hidden" not in payload["provider_permitted"]
        assert "hidden" not in json.dumps(payload)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "answer",
        [None, "offered", {"state": "offered"}, DecisionModelOffer("maybe"), 1],
        ids=["none", "a-string", "a-dict", "an-unknown-state", "a-number"],
    )
    async def test_an_answer_that_is_not_one_of_the_three_states_is_hidden(
        self, monkeypatch, answer
    ):
        _install(monkeypatch, _entry(check=_Check(answer)))
        assert "entries" in (payload := await _get())
        assert payload["entries"] == []

    @pytest.mark.asyncio
    async def test_a_check_that_raises_is_hidden(self, monkeypatch, caplog):
        check = _Check()
        check.raises = RuntimeError(f"lookup failed for {SECRET_STATE}")
        _install(monkeypatch, _entry(check=check))
        with caplog.at_level(logging.DEBUG):
            payload = await _get()
        assert payload["entries"] == []
        assert decision_models.last_offer("acme") == HIDDEN
        assert "RuntimeError" in caplog.text
        assert SECRET_STATE not in caplog.text, "only the exception's class is logged"

    @pytest.mark.asyncio
    async def test_a_check_that_is_not_a_coroutine_function_is_hidden(self, monkeypatch):
        _install(monkeypatch, _entry(check=lambda: OFFERED))
        assert (await _get())["entries"] == []

    @pytest.mark.asyncio
    async def test_a_slow_check_is_hidden_and_does_not_hold_the_list(self, monkeypatch):
        slow = _Check()
        slow.hangs = True
        _install(monkeypatch, _entry("acme", check=slow))
        # The expired path: a check that never answers has run out of time at once.
        monkeypatch.setattr(decision_models, "CHECK_TIMEOUT_SECS", 0)
        # Bounded by the seam's own timeout; the outer bound only fails the test.
        payload = await asyncio.wait_for(_get(), timeout=FALLBACK_TIMEOUT_SECS)
        assert payload["entries"] == []
        assert payload["active"] == "jev"
        assert decision_models.last_offer("acme") == HIDDEN
        assert slow.calls == 1

    @pytest.mark.asyncio
    async def test_one_entrys_failed_check_does_not_hide_another(self, monkeypatch):
        broken = _Check()
        broken.raises = RuntimeError("boom")
        _install(monkeypatch, _entry("acme", check=broken), _entry("zeta"))
        assert set(_rows_by_id(await _get())) == {"zeta"}

    @pytest.mark.asyncio
    async def test_the_reason_is_one_bounded_line_and_only_a_sign_in_action_survives(
        self, monkeypatch
    ):
        offer = DecisionModelOffer(
            DECISION_MODEL_UNAVAILABLE,
            reason="Not   for this\naccount. " + "x" * 400,
            action=ProviderAction(kind="open-url", label="https://evil.example"),
        )
        _install(monkeypatch, _entry(check=_Check(offer)))
        row = _rows_by_id(await _get())["acme"]
        assert row["reason"].startswith("Not for this account. ")
        assert len(row["reason"]) == 200
        assert row["action"] is None

    @pytest.mark.asyncio
    async def test_an_offered_answer_carries_no_reason_or_action(self, monkeypatch):
        offer = DecisionModelOffer(
            DECISION_MODEL_OFFERED,
            reason="ignored",
            action=ProviderAction(kind=PROVIDER_ACTION_LOGIN, label="ignored"),
        )
        _install(monkeypatch, _entry(check=_Check(offer)))
        row = _rows_by_id(await _get())["acme"]
        assert (row["available"], row["reason"], row["action"]) == (True, "", None)

    @pytest.mark.asyncio
    async def test_each_get_runs_each_check_once(self, monkeypatch):
        acme, zeta = _Check(), _Check(SIGN_IN)
        _install(monkeypatch, _entry("acme", check=acme), _entry("zeta", check=zeta))
        await _get()
        await _get()
        assert (acme.calls, zeta.calls) == (2, 2)

    @pytest.mark.asyncio
    async def test_a_non_owner_get_runs_no_check(self, monkeypatch):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_provider_get

        check = _Check()
        _install(monkeypatch, _entry(check=check))
        resp = await api_decisions_provider_get(_request(user="someone-else"))
        assert resp.status == 403
        assert check.calls == 0

    @pytest.mark.asyncio
    async def test_the_policy_answer_of_a_listed_entry(self, monkeypatch):
        _install(monkeypatch, _entry("acme"), _entry("zeta"))
        _install_policy(monkeypatch, {"scopes": {"providers": {"mode": "deny", "deny": ["acme"]}}})
        permitted = (await _get())["provider_permitted"]
        assert (permitted["acme"], permitted["zeta"]) == (False, True)
        _install_policy(
            monkeypatch,
            {"scopes": {"endpoints": {"mode": "deny", "deny": ["decide.zeta.example"]}}},
        )
        permitted = (await _get())["provider_permitted"]
        assert (permitted["acme"], permitted["zeta"]) == (True, False)
        _install_policy(monkeypatch, {"enabled": False})
        permitted = (await _get())["provider_permitted"]
        assert (permitted["acme"], permitted["zeta"]) == (False, False)


# ---------------------------------------------------------------------------
# Picking an entry
# ---------------------------------------------------------------------------


class TestPicking:
    @pytest.mark.asyncio
    async def test_a_pick_and_a_consent_each_ask_the_model_again(self, monkeypatch, audit, runtime):
        """What it last failed with may be put right by either."""
        from kiro_crew.decisions import pause
        from kiro_crew.decisions.impl_systemone import ProviderHttpError

        _install(monkeypatch, _entry())
        for change in (lambda: _put({"preset": "acme"}), lambda: _consent_put({"enabled": False})):
            pause.Attempt("m", pause.generation()).failed(ProviderHttpError(401))
            assert pause.held("m")
            assert (await change())[0] == 200
            assert not pause.held("m")

    @pytest.mark.asyncio
    async def test_a_pick_that_changed_the_model_keeps_the_new_ones_first_failure(
        self, monkeypatch, audit, runtime
    ):
        """The config watcher asked again when the change took effect."""
        from kiro_crew.decisions import pause
        from kiro_crew.decisions.impl_systemone import ProviderHttpError

        async def applied() -> None:
            pause.clear()
            pause.Attempt("m", pause.generation()).failed(ProviderHttpError(402))

        _install(monkeypatch, _entry())
        monkeypatch.setattr("kiro_crew.dashboard.handlers.core._hot_apply_after_write", applied)
        assert (await _put({"preset": "acme"}))[0] == 200
        assert pause.held("m")

    @pytest.mark.asyncio
    async def test_a_pick_writes_the_address_the_route_built_and_audits_it(
        self, monkeypatch, audit, runtime
    ):
        check = _Check()
        entry = _entry(
            check=check, timeout_ms=2500
        )  # flake-ok: entry data the route writes to the config, no wait rides on it
        _install(monkeypatch, entry)
        status, payload = await _put({"preset": "acme"})
        assert status == 200
        assert _provider_config() == {
            "endpoint": ACME,
            "model": "acme-decider-1",
            "timeout_ms": 2500,
        }
        assert (payload["active"], payload["saved_entry"]) == ("acme", "acme")
        assert payload["configured_endpoint"] == ACME
        assert check.calls == 1, "the pick asks this entry's check, once"
        assert runtime == [("deactivate",)], "a local model the owner left stops"
        row = [r for r in audit if r["operation"] == "decisions_provider_put"][-1]
        assert row["outcome"] == "allowed"
        assert f"endpoint={ACME}" in row["resources"]
        assert "consent_carried=False" in row["resources"]

    @pytest.mark.asyncio
    async def test_a_pick_asks_only_the_picked_entrys_check(self, monkeypatch):
        acme, zeta = _Check(), _Check()
        _install(monkeypatch, _entry("acme", check=acme), _entry("zeta", check=zeta))
        assert (await _put({"preset": "zeta"}))[0] == 200
        assert (acme.calls, zeta.calls) == (0, 1)
        # Picking a built-in model asks no entry at all.
        assert (await _put({"preset": "none"}))[0] == 200
        assert (acme.calls, zeta.calls) == (0, 1)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"preset": "acme", "endpoint": "https://evil.example"},
            {"preset": "acme", "model": "other"},
            {"preset": "acme", "timeout_ms": 60000},
            {"preset": "edition://acme"},
            {"preset": "ACME"},
            {"preset": "acme "},
            {"preset": "ghost"},
            {"preset": ["acme"]},
        ],
        ids=[
            "an-endpoint",
            "a-model",
            "a-timeout",
            "the-address",
            "upper-case",
            "a-trailing-space",
            "an-unregistered-id",
            "a-list",
        ],
    )
    async def test_no_body_field_is_written_and_an_unregistered_id_is_a_400(
        self, monkeypatch, body, audit
    ):
        check = _Check()
        _install(monkeypatch, _entry(check=check))
        status, payload = await _put(body)
        assert status == 400
        assert payload == {"error": INVALID_BODY_ERROR, "code": "decisions_provider_invalid_body"}
        assert _provider_config() == {}
        assert check.calls == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("who", [{"user": "someone-else"}, {"app": "some-app"}])
    async def test_a_non_owner_cannot_pick(self, monkeypatch, audit, who):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_provider_put

        check = _Check()
        _install(monkeypatch, _entry(check=check))
        resp = await api_decisions_provider_put(_request(body={"preset": "acme"}, **who))
        assert resp.status == 403
        assert json.loads(resp.text)["code"] == "dashboard_owner_required"
        assert _provider_config() == {}
        assert check.calls == 0
        assert {r["outcome"] for r in audit} == {"denied"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("offer", "error"),
        [
            (SIGN_IN, "Sign in to Acme to use this model."),
            (
                DecisionModelOffer(DECISION_MODEL_UNAVAILABLE),
                "this decision model is not available",
            ),
            (HIDDEN, "this decision model is not available"),
        ],
        ids=["shown-with-a-reason", "shown-without-a-reason", "hidden"],
    )
    async def test_a_pick_of_an_entry_that_is_not_available_keeps_the_model_in_use(
        self, monkeypatch, audit, offer, error
    ):
        """Refused on the server, whatever the page drew: a signed-out pick writes nothing."""
        _install(monkeypatch, _entry(check=_Check(offer)))
        assert (await _put({"preset": "none"}))[0] == 200
        before = _provider_config()
        status, payload = await _put({"preset": "acme"})
        assert status == 409
        assert payload == {
            "error": error,
            "code": "decisions_provider_entry_unavailable",
            "field": "",
        }
        assert _provider_config() == before
        row = [r for r in audit if r["operation"] == "decisions_provider_put"][-1]
        assert (row["outcome"], row["error"]) == (
            "denied",
            "decisions_provider_entry_unavailable",
        )

    @pytest.mark.asyncio
    async def test_a_pick_whose_check_raises_is_refused(self, monkeypatch):
        check = _Check()
        check.raises = RuntimeError("boom")
        _install(monkeypatch, _entry(check=check))
        status, payload = await _put({"preset": "acme"})
        assert (status, payload["code"]) == (409, "decisions_provider_entry_unavailable")
        assert _provider_config() == {}

    @pytest.mark.asyncio
    async def test_an_entry_offered_when_the_page_loaded_and_not_at_the_pick(self, monkeypatch):
        check = _Check()
        _install(monkeypatch, _entry(check=check))
        assert _rows_by_id(await _get())["acme"]["available"] is True
        check.offer = SIGN_IN
        status, _ = await _put({"preset": "acme"})
        assert status == 409
        assert _provider_config() == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "policy",
        [
            {"scopes": {"providers": {"mode": "deny", "deny": ["acme"]}}},
            {"scopes": {"providers": {"mode": "allow", "allow": ["jev"]}}},
            {"scopes": {"endpoints": {"mode": "deny", "deny": [ACME_HOST]}}},
            {"enabled": False},
        ],
        ids=["its-entry-denied", "a-list-that-omits-it", "its-host-denied", "the-off-switch"],
    )
    async def test_the_fleet_policy_refuses_a_pick_before_the_check_runs(
        self, monkeypatch, audit, policy
    ):
        check = _Check()
        _install(monkeypatch, _entry(check=check))
        _install_policy(monkeypatch, policy)
        status, payload = await _put({"preset": "acme"})
        assert status == 403
        assert payload["code"] == "decisions_capability_denied"
        assert _provider_config() == {}
        assert check.calls == 0
        row = [r for r in audit if r["operation"] == "decisions_provider_put"][-1]
        assert (row["outcome"], row["error"]) == ("denied", "decisions_capability_denied")

    @pytest.mark.asyncio
    async def test_a_policy_that_allows_the_entry_lets_it_be_picked(self, monkeypatch, sel_rows):
        _install(monkeypatch, _entry())
        _install_policy(
            monkeypatch,
            {
                "scopes": {
                    "providers": {"mode": "allow", "allow": ["acme"]},
                    "endpoints": {"mode": "allow", "allow": [ACME_HOST]},
                }
            },
        )
        assert (await _put({"preset": "acme"}))[0] == 200
        items = [r.get("item") for r in sel_rows()]
        assert "providers:acme" in items
        assert f"endpoints:{ACME_HOST}" in items


# ---------------------------------------------------------------------------
# Consent: asked for this entry, never carried from another model
# ---------------------------------------------------------------------------


class TestConsent:
    @pytest.mark.asyncio
    async def test_a_consent_given_for_another_model_is_not_carried(self, monkeypatch, keystone):
        oracle = _Oracle()
        _install(monkeypatch, _entry(provider=oracle.factory))
        keystone(True)  # A standing consent, recorded for the hosted model.
        recorded = keystone.path.read_bytes()
        assert (await _put({"preset": "acme"}))[0] == 200
        _apply_live(monkeypatch)
        assert keystone.path.read_bytes() == recorded, "the keystone is not rewritten"
        assert consent.permits(ACME) is False
        view = await _consent_get()
        assert (view["enabled"], view["permits"], view["configured_endpoint"]) == (
            True,
            False,
            ACME,
        )
        assert await _decide(_config(ACME, "acme-decider-1")) is None
        assert oracle.built == [] and oracle.calls == []

    @pytest.mark.asyncio
    async def test_consent_is_given_for_the_entrys_own_address(self, monkeypatch, keystone):
        oracle = _Oracle()
        _install(monkeypatch, _entry(provider=oracle.factory))
        assert (await _put({"preset": "acme"}))[0] == 200
        _apply_live(monkeypatch)
        # The owner must echo the address they reviewed; another one is refused.
        status, body = await _consent_put({"enabled": True, "endpoint": HOSTED})
        assert (status, body["code"]) == (409, "decisions_consent_endpoint_changed")
        status, view = await _consent_put({"enabled": True, "endpoint": ACME})
        assert status == 200
        assert (view["endpoint"], view["permits"], view["withdrawn"]) == (ACME, True, False)
        assert await _decide(_config(ACME, "acme-decider-1")) is not None
        assert len(oracle.calls) == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("offer", [SIGN_IN, HIDDEN], ids=["shown", "hidden"])
    async def test_consent_cannot_be_turned_on_for_an_entry_that_is_not_available(
        self, monkeypatch, keystone, offer
    ):
        check = _Check()
        _install(monkeypatch, _entry(check=check))
        assert (await _put({"preset": "acme"}))[0] == 200
        _apply_live(monkeypatch)
        check.offer = offer
        await _get()
        status, body = await _consent_put({"enabled": True, "endpoint": ACME})
        assert (status, body["code"]) == (409, "decisions_consent_no_model")
        assert not keystone.path.exists()

    @pytest.mark.asyncio
    async def test_a_recorded_consent_reads_as_not_sending_while_the_entry_is_stopped(
        self, monkeypatch, keystone
    ):
        check = _Check()
        _install(monkeypatch, _entry(check=check))
        assert (await _put({"preset": "acme"}))[0] == 200
        _apply_live(monkeypatch)
        keystone(True, endpoint=ACME)
        assert (await _consent_get())["permits"] is True
        check.offer = HIDDEN
        await _get()
        view = await _consent_get()
        # ``withdrawn`` keeps the card from advising "off and on again" for it.
        assert (view["enabled"], view["permits"], view["withdrawn"]) == (True, False, True)
        # Turning consent off stays possible.
        status, view = await _consent_put({"enabled": False})
        assert (status, view["enabled"]) == (200, False)


# ---------------------------------------------------------------------------
# The gate: what is sent, and when nothing is
# ---------------------------------------------------------------------------


class TestTheGate:
    @pytest.mark.asyncio
    async def test_a_picked_consented_entry_answers_through_its_own_provider(
        self, monkeypatch, keystone, hosted_oracle
    ):
        oracle = _Oracle()
        _install(monkeypatch, _entry(provider=oracle.factory))
        keystone(True, endpoint=ACME)
        config = _config(ACME, "acme-decider-1")
        answers = await _decide(config)
        assert answers is not None and answers["verdict"].value == "DUP"
        assert oracle.calls == [(SECRET_STATE, QUESTIONS)]
        assert oracle.built == [(config.decisions.provider, "acme-decider-1")]
        assert hosted_oracle.calls == [], "the built-in client is not the one asked"

    def test_the_entrys_spec_is_text_only_and_governed_as_hosted(self, monkeypatch):
        _install(monkeypatch, _entry())
        spec = provider_mod.select(provider_mod.LANE_ENDPOINT, endpoint=ACME, model="x")
        assert spec.id == "edition:acme"
        assert spec.supports == provider_mod.QUESTION_KINDS | {provider_mod.CAPABILITY_CALL}
        assert spec.governance_row == provider_mod.ROW_DECISIONS
        assert spec.egress == provider_mod.EGRESS_THIRD_PARTY
        assert spec.authority == provider_mod.AUTHORITY_KEYSTONE
        image = frozenset({provider_mod.CAPABILITY_IMAGE})
        assert gate_mod.provider_supports(image, _config(ACME, "x")) is False
        assert capability.provider_id(ACME, "x") == "acme"

    @pytest.mark.asyncio
    async def test_a_decision_never_runs_the_check(self, monkeypatch, keystone):
        check, oracle = _Check(), _Oracle()
        _install(monkeypatch, _entry(check=check, provider=oracle.factory))
        keystone(True, endpoint=ACME)
        for _ in range(3):
            assert await _decide(_config(ACME, "acme-decider-1")) is not None
        assert gate_mod.is_enabled(POINT, config=_config(ACME, "acme-decider-1")) is True
        assert check.calls == 0

    @pytest.mark.asyncio
    async def test_a_fresh_process_with_a_provider_that_refuses_sends_nothing(
        self, monkeypatch, keystone, decision_rows, caplog
    ):
        """The restart case: a picked entry, no GET yet, a provider that refuses.

        Core has no answer from the check and does not ask for one, so the pick
        stands and the provider is the gate. Its refusal is the decision's ``None``,
        which every caller reads as "use the built-in rule".
        """
        check, oracle = _Check(), _Oracle()
        oracle.refuses = True
        _install(monkeypatch, _entry(check=check, provider=oracle.factory))
        keystone(True, endpoint=ACME)
        assert decision_models.last_offer("acme") is None
        with caplog.at_level(logging.DEBUG):
            assert await _decide(_config(ACME, "acme-decider-1")) is None
        assert oracle.calls == [], "nothing was sent"
        assert check.calls == 0, "and the check was not run to find out"
        # The refusal's reason word is on the row, apart from a real failure.
        assert [row.get("error") for row in decision_rows] == ["refused:signed-out"]
        assert SECRET_STATE not in json.dumps(decision_rows, default=str)
        said = [r for r in caplog.records if " provider " in r.getMessage()]
        assert [(r.levelno, r.getMessage()) for r in said] == [
            (
                logging.WARNING,
                "decisions: skills.select provider refused the decision (DecisionRefused)",
            )
        ]
        assert SECRET_STATE not in caplog.text, "the refusal's own message is not logged"

    @pytest.mark.asyncio
    async def test_a_fresh_process_with_a_provider_that_answers_keeps_the_pick(
        self, monkeypatch, keystone
    ):
        """The other half of the restart case: the pick stands under its consent."""
        oracle = _Oracle()
        _install(monkeypatch, _entry(provider=oracle.factory))
        keystone(True, endpoint=ACME)
        assert decision_models.blocks(ACME) is False
        assert await _decide(_config(ACME, "acme-decider-1")) is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "offer", [SIGN_IN, HIDDEN, "raises"], ids=["shown", "hidden", "raises"]
    )
    async def test_a_not_available_answer_stops_the_entry_and_an_offered_one_lifts_the_stop(
        self, monkeypatch, keystone, decision_rows, offer
    ):
        check, oracle = _Check(), _Oracle()
        _install(monkeypatch, _entry(check=check, provider=oracle.factory))
        keystone(True, endpoint=ACME)
        config = _config(ACME, "acme-decider-1")
        assert await _decide(config) is not None
        if offer == "raises":
            check.raises = RuntimeError("boom")
        else:
            check.offer = offer
        await _get()
        assert decision_models.blocks(ACME) is True
        assert gate_mod.is_enabled(POINT, config=config) is False
        assert await _decide(config) is None
        assert len(oracle.built) == 1, "a stopped entry's provider is not even built"
        assert len(decision_rows) == 1, "and no decision row is written for it"
        # The same process, no restart: a later GET that answers offered lifts it.
        check.raises, check.offer = None, OFFERED
        await _get()
        assert decision_models.blocks(ACME) is False
        assert await _decide(config) is not None
        assert len(oracle.calls) == 2

    @pytest.mark.asyncio
    async def test_an_address_that_names_no_registered_entry_is_never_sent_to(
        self, monkeypatch, keystone, hosted_oracle
    ):
        _install(monkeypatch, _entry("acme"))
        for address in ("edition://ghost", "edition://", "edition://acme/extra", "edition://ACME"):
            keystone(True, endpoint=address)
            assert await _decide(_config(address, "x")) is None
            assert gate_mod.is_enabled(POINT, config=_config(address, "x")) is False
        assert hosted_oracle.calls == [] and hosted_oracle.built == []

    @pytest.mark.asyncio
    async def test_an_entry_address_left_in_the_config_of_a_standalone_install_sends_nothing(
        self, monkeypatch, keystone, hosted_oracle
    ):
        """The edition was removed and the config still names its entry."""
        monkeypatch.setattr(decision_models, "installed_context", lambda: None)
        keystone(True, endpoint=ACME)
        assert await _decide(_config(ACME, "acme-decider-1")) is None
        assert hosted_oracle.calls == []
        # The list names it as an address set by hand, as it does any unknown one.
        _write_config_endpoint(ACME)
        payload = await _get()
        assert payload["active"] == "custom"
        assert set(payload) == PRE_SEAM_KEYS

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "policy",
        [
            {"scopes": {"providers": {"mode": "deny", "deny": ["acme"]}}},
            {"scopes": {"providers": {"mode": "allow", "allow": ["jev"]}}},
            {"scopes": {"endpoints": {"mode": "deny", "deny": [ACME_HOST]}}},
            {"scopes": {"models": {"mode": "deny", "deny": ["acme-decider-1"]}}},
            {"enabled": False},
        ],
        ids=["its-entry", "a-list-that-omits-it", "its-host", "its-model", "the-off-switch"],
    )
    async def test_the_fleet_policy_stops_a_picked_entry(self, monkeypatch, keystone, policy):
        oracle = _Oracle()
        _install(monkeypatch, _entry(provider=oracle.factory))
        keystone(True, endpoint=ACME)
        recorded = keystone.path.read_bytes()
        _install_policy(monkeypatch, policy)
        assert await _decide(_config(ACME, "acme-decider-1")) is None
        assert oracle.calls == []
        assert keystone.path.read_bytes() == recorded, "the consent is left in place"

    @pytest.mark.asyncio
    async def test_the_ceiling_is_asked_about_the_entrys_id_host_and_model(
        self, monkeypatch, keystone, sel_rows
    ):
        _install(monkeypatch, _entry(provider=_Oracle().factory))
        keystone(True, endpoint=ACME)
        _install_policy(monkeypatch, {"enabled": True})
        assert await _decide(_config(ACME, "acme-decider-1")) is not None
        # On the send path an all-permitted check writes one row naming its items.
        items = [i for r in sel_rows() for i in str(r.get("item") or "").split("; ")]
        assert "providers:acme" in items
        assert f"endpoints:{ACME_HOST}" in items
        assert "models:acme-decider-1" in items
        assert not any("endpoints:acme" == item for item in items)


# ---------------------------------------------------------------------------
# A pick that turned not available: listed as saved, and it can be cleared
# ---------------------------------------------------------------------------


class TestASavedPickThatIsNotAvailable:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("offer", "row_fields"),
        [
            (
                SIGN_IN,
                (
                    False,
                    "Sign in to Acme to use this model.",
                    {"kind": "login", "label": "Sign in to Acme"},
                ),
            ),
            (HIDDEN, (False, "", None)),
        ],
        ids=["shown", "hidden"],
    )
    async def test_it_is_listed_as_saved_and_clearing_it_writes_no_model(
        self, monkeypatch, offer, row_fields
    ):
        check = _Check()
        _install(monkeypatch, _entry(check=check))
        assert (await _put({"preset": "acme"}))[0] == 200
        check.offer = offer
        payload = await _get()
        # "No model" is what answers; the config still names the entry.
        assert (payload["active"], payload["saved_entry"]) == ("none", "acme")
        assert payload["configured_endpoint"] == ACME
        assert _provider_config()["endpoint"] == ACME, "the config is not rewritten"
        row = _rows_by_id(payload)["acme"]
        assert (row["available"], row["reason"], row["action"]) == row_fields
        assert payload["still_sending"] is None
        # The way to clear it: "No model", which is never refused.
        status, cleared = await _put({"preset": "none"})
        assert status == 200
        assert _provider_config()["endpoint"] == "none"
        assert "saved_entry" not in cleared
        assert cleared["active"] == "none"
        if offer is HIDDEN:
            assert cleared["entries"] == [], "once cleared, a hidden entry is gone again"

    @pytest.mark.asyncio
    async def test_a_saved_entry_the_policy_refuses_reads_the_same_way(self, monkeypatch):
        _install(monkeypatch, _entry())
        assert (await _put({"preset": "acme"}))[0] == 200
        _install_policy(monkeypatch, {"scopes": {"providers": {"mode": "deny", "deny": ["acme"]}}})
        payload = await _get()
        assert (payload["active"], payload["saved_entry"]) == ("none", "acme")
        assert payload["provider_permitted"]["acme"] is False
        assert _rows_by_id(payload)["acme"]["available"] is True

    @pytest.mark.asyncio
    async def test_a_saved_entry_in_a_fresh_process_reads_as_in_use_before_any_check(
        self, monkeypatch
    ):
        """The read after a write that is not the GET runs no check: the pick stands."""
        from kiro_crew.dashboard.handlers.decisions import _provider_payload

        check = _Check()
        _install(monkeypatch, _entry(check=check))
        assert (await _put({"preset": "acme"}))[0] == 200
        decision_models._offers.clear()
        calls = check.calls
        payload = await asyncio.to_thread(_provider_payload)
        assert (payload["active"], payload["saved_entry"]) == ("acme", "acme")
        assert _rows_by_id(payload)["acme"]["available"] is True
        assert check.calls == calls

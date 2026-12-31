"""The per-model allow list (``capabilities.decisions`` ``providers``) and the off switch.

Every decision model the picker offers has its own entry, asked as
``providers:<id>`` wherever the row is read for the configured provider: the send
path (``gate._consented_for``), the provider and consent writes, the runtime resume
and the settings read. These tests install a REAL policy and run the real
evaluator; only SEL and the local runtime are faked.

Four properties are pinned:

* no policy, or a policy that does not name the list, allows every model, so the
  standalone default and every saved selection keep working after an upgrade;
* a model the list refuses is neither selectable (``403`` on the PUT) nor used (the
  gate sends nothing to it, whichever writer named it in ``config.json``);
* a refusal leaves the recorded consent in place and inert: it is never widened or
  erased, and it counts again once a policy allows the model;
* the edition snippet the decisions spec documents parses and refuses the hosted
  provider alone.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT as HOSTED
from kiro_crew.config.sections import DecisionProviderConfig, DecisionsConfig
from kiro_crew.decisions import capability, consent
from kiro_crew.decisions import gate as gate_mod
from kiro_crew.decisions import local_models
from kiro_crew.decisions.audit_batch import JOIN as _JOIN
from kiro_crew.decisions.types import Answer, Choice

POINT = "skills.select"
QUESTIONS = [Choice(id="verdict", prompt="Which skill?", options=["NONE", "DUP"])]
PRESET_IDS = [m.id for m in local_models.LOCAL_MODELS]
#: The fragment an edition's bundled ``security_policy.json`` carries to refuse the
#: hosted provider and its host (docs/system-specs/modules/decisions.md section 7.2):
#: the ``providers`` entry for the provider, the ``endpoints`` list for the host in any
#: spelling, since only the exact hosted address counts as ``jev``.
EDITION_DECISIONS = {
    "scopes": {
        "providers": {"mode": "deny", "deny": ["jev"]},
        "endpoints": {"mode": "deny", "deny": ["api.typesafe.ai"]},
    }
}


def _install_policy(monkeypatch, decisions: dict | None) -> None:
    """Install a ceiling whose ``capabilities.decisions`` is *decisions* (None: no policy)."""
    from kiro_crew.platform import context as pc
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
    monkeypatch.setattr(pc, "current_context", lambda: SimpleNamespace(governance=ceiling))


def _allow(*ids: str) -> dict:
    return {"scopes": {"providers": {"mode": "allow", "allow": list(ids)}}}


def _deny(*ids: str) -> dict:
    return {"scopes": {"providers": {"mode": "deny", "deny": list(ids)}}}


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


class _FakeRuntime:
    """The gateway's local runtime, attesting whatever preset a test names."""

    def __init__(self) -> None:
        self.calls: list[tuple] = []
        self.state = {
            "preset": "",
            "state": "idle",
            "port": 0,
            "bytes_done": 0,
            "bytes_total": 0,
            "error": "",
        }

    def status(self):
        return dict(self.state)

    def installed_ids(self):
        return []

    def downloaded_ids(self):
        return []

    def activate(self, m, port):
        self.calls.append(("activate", m.id, port))

    def deactivate(self, *, wait=False):
        self.calls.append(("deactivate",))

    def serve(self, preset_id: str, port: int) -> None:
        self.state.update(preset=preset_id, state="running", port=port)


@pytest.fixture(autouse=True)
def runtime(_floor_monkeypatch):
    from kiro_crew.decisions import local_runtime

    fake = _FakeRuntime()
    _floor_monkeypatch.setattr(local_runtime, "get_runtime", lambda: fake)
    _floor_monkeypatch.setattr(local_runtime, "free_port", lambda preferred: preferred)
    return fake


def _config(endpoint: str = "", model: str | None = None):
    kwargs: dict = {"timeout_ms": 1000}
    if endpoint:
        kwargs["endpoint"] = endpoint
    if model is not None:
        kwargs["model"] = model
    return SimpleNamespace(
        decisions=DecisionsConfig(bucket=100, provider=DecisionProviderConfig(**kwargs))
    )


class _RecordingOracle:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def ask(self, state, questions):
        self.calls.append((state, questions))
        return {q.id: Answer(id=q.id, value="DUP", p=0.9, confidence=0.9) for q in questions}


@pytest.fixture
def oracle(monkeypatch):
    """Answers every decision; records whether anything was sent."""
    import kiro_crew.decisions.impl_systemone as impl_mod

    fake = _RecordingOracle()
    monkeypatch.setattr(impl_mod, "SystemOneProvider", lambda provider: fake)
    monkeypatch.setattr("kiro_crew.decisions.log.append", lambda *a, **k: True)
    return fake


# The data: one catalog row, one id per decision model


class TestTheListIsCatalogData:
    def test_the_row_carries_the_providers_list_as_identifiers(self):
        from kiro_crew.platform.governance_parts.catalog import SCOPE_CATALOG

        spec = SCOPE_CATALOG[capability.DECISIONS_SCOPE]
        assert spec.scope_matchers[capability.PROVIDERS_LIST] == "identifier"
        # The lists that shipped before it are unchanged.
        assert {"models", "points", "endpoints"} <= set(spec.scope_matchers)

    def test_every_decision_model_has_one_id(self):
        ids = capability.provider_ids()
        assert len(ids) == len(set(ids))
        assert set(ids) == {"jev", *PRESET_IDS, "sagemaker"}
        assert capability.PROVIDER_NONE not in ids

    def test_the_ids_are_stable_policy_ids(self):
        """A policy names these literally: a rename turns an allow or deny into a no-op."""
        assert capability.provider_ids() == (
            "jev",
            "plumb-4b",
            "strands-decider-2b",
            "laya",
            "sagemaker",
        )

    def test_the_ids_are_the_stored_picker_ids(self):
        """Saved selections keep their meaning: the ids are the ones config already spells."""
        from kiro_crew.dashboard.handlers.decisions_sagemaker import PRESET_SAGEMAKER

        assert capability.PROVIDER_HOSTED == local_models.PRESET_HOSTED
        assert capability.PROVIDER_NONE == local_models.PRESET_NONE
        assert capability.PROVIDER_SAGEMAKER == PRESET_SAGEMAKER


class TestProviderId:
    @pytest.mark.parametrize(
        ("endpoint", "model", "expected"),
        [
            (HOSTED, "jev-latest", "jev"),
            ("none", "", "none"),
            ("sagemaker://decision-model-a?region=us-west-2", "jev-latest", "sagemaker"),
            # The scheme alone picks the SageMaker client, so a malformed one is it too.
            ("sagemaker://", "x", "sagemaker"),
            # A hand-written endpoint has no list id: the list does not govern it.
            ("https://proxy.example/v1/systemone", "jev-latest", None),
            ("http://127.0.0.1:9999/v1/systemone", "jev-latest", None),
        ],
    )
    def test_each_address_shape_names_its_model(self, endpoint, model, expected):
        assert capability.provider_id(endpoint, model) == expected

    def test_a_route_built_preset_address_is_that_preset(self):
        for m in local_models.LOCAL_MODELS:
            endpoint = local_models.endpoint_for(m.default_port)
            assert capability.provider_id(endpoint, m.model) == m.id


# Use time: the gate sends nothing to a refused model


def _decide(config) -> object:
    return asyncio.run(gate_mod.decide(POINT, "hi", QUESTIONS, config=config))


class TestTheGateHonoursTheList:
    def test_no_policy_sends_to_every_saved_selection(self, monkeypatch, keystone, oracle):
        """Upgrade compatibility: no policy reads exactly as before."""
        _install_policy(monkeypatch, None)
        keystone(True)
        assert _decide(_config()) is not None
        assert len(oracle.calls) == 1

    def test_a_policy_without_the_list_sends(self, monkeypatch, keystone, oracle):
        _install_policy(monkeypatch, {"enabled": True})
        keystone(True)
        assert _decide(_config()) is not None

    def test_the_hosted_entry_allowed_sends(self, monkeypatch, keystone, oracle):
        _install_policy(monkeypatch, _allow("jev"))
        keystone(True)
        assert _decide(_config()) is not None
        # An all-permitted decision writes one row naming every item it asked about.
        items = [i for r in self._rows(monkeypatch) for i in str(r.get("item") or "").split("; ")]
        assert "providers:jev" in items

    @pytest.mark.parametrize("policy", [_deny("jev"), _allow("laya"), _allow()])
    def test_a_refused_model_is_sent_nothing_and_its_consent_stays_inert(
        self, monkeypatch, keystone, oracle, policy
    ):
        _install_policy(monkeypatch, policy)
        keystone(True)
        recorded = keystone.path.read_bytes()
        assert gate_mod.is_enabled(POINT, config=_config()) is False
        assert _decide(_config()) is None
        assert oracle.calls == [], "a refused model must not be reached"
        assert keystone.path.read_bytes() == recorded, "the consent is left in place"

    def test_the_consent_counts_again_once_a_policy_allows_the_model(
        self, monkeypatch, keystone, oracle
    ):
        keystone(True)
        _install_policy(monkeypatch, _deny("jev"))
        assert _decide(_config()) is None
        _install_policy(monkeypatch, _deny("laya"))
        assert _decide(_config()) is not None
        assert len(oracle.calls) == 1

    def test_a_refused_model_written_into_config_by_hand_is_not_used(
        self, monkeypatch, keystone, oracle
    ):
        """A config.json writer cannot route around the list: the hosted default named by
        hand is the hosted provider's entry, whoever wrote it."""
        _install_policy(monkeypatch, _deny("jev"))
        keystone(True, endpoint=HOSTED)
        assert _decide(_config(endpoint=HOSTED)) is None
        assert oracle.calls == []

    def test_a_local_preset_answers_to_its_own_entry(self, monkeypatch, keystone, oracle, runtime):
        laya = local_models.get("laya")
        endpoint = local_models.endpoint_for(laya.default_port)
        runtime.serve(laya.id, laya.default_port)
        keystone(True, endpoint=endpoint)
        _install_policy(monkeypatch, _allow("plumb-4b"))
        assert _decide(_config(endpoint=endpoint, model=laya.model)) is None
        _install_policy(monkeypatch, _allow("laya"))
        assert _decide(_config(endpoint=endpoint, model=laya.model)) is not None

    def test_the_off_switch_refuses_every_model(self, monkeypatch, keystone, oracle):
        _install_policy(monkeypatch, {"enabled": False, **_allow("jev")})
        keystone(True)
        assert _decide(_config()) is None
        assert oracle.calls == []

    def test_a_policy_swap_between_the_row_and_the_entry_denies(self, monkeypatch):
        _install_policy(monkeypatch, None)
        generations = iter([1, 2])
        monkeypatch.setattr(capability, "_answer_generation", lambda: next(generations))
        assert capability.is_decisions_denied(provider="jev") is True

    def test_no_model_is_never_asked_about(self, monkeypatch, sel_rows):
        _install_policy(monkeypatch, _allow())
        assert capability.is_decisions_denied(provider="none") is False
        assert not any("providers:" in str(r.get("item")) for r in sel_rows())

    @staticmethod
    def _rows(monkeypatch) -> list[dict]:
        import kiro_crew.sel as sel_mod

        return [c.kwargs for c in sel_mod.sel().log_governance_decision.call_args_list]


# The send path's governance rows: one row per check when every item permits

#: The two rows of one sampled send to the hosted default: the consent check's
#: items, then the target check's.
_CONSENT_ITEMS = ["capabilities.decisions", "providers:jev"]


class TestTheGateWritesOneRowPerCheck:
    def test_an_all_permitted_decision_writes_one_row_per_check(
        self, monkeypatch, keystone, oracle, sel_rows
    ):
        _install_policy(monkeypatch, {"enabled": True})
        keystone(True)
        assert _decide(_config()) is not None

        consent_row, targets_row = sel_rows()
        assert consent_row["item"].split(_JOIN) == _CONSENT_ITEMS
        targets = targets_row["item"].split(_JOIN)
        assert targets[0] == "points:skills.select"
        assert any(i.startswith("models:") for i in targets)
        assert any(i.startswith("endpoints:") for i in targets)
        for row in (consent_row, targets_row):
            items = row["item"].split(_JOIN)
            assert row["outcome"] == "allowed"
            for key in ("rule", "layer", "reason"):
                assert len(row[key].split(_JOIN)) == len(items), key

    def test_a_denial_writes_its_checks_rows_one_per_item(
        self, monkeypatch, keystone, oracle, sel_rows
    ):
        _install_policy(
            monkeypatch, {"scopes": {"points": {"mode": "deny", "deny": ["skills.select"]}}}
        )
        keystone(True)
        assert _decide(_config()) is None
        rows = sel_rows()
        # The consent check permitted and is one row; the target check denied.
        assert rows[0]["item"].split(_JOIN) == _CONSENT_ITEMS
        target_rows = rows[1:]
        assert len(target_rows) >= 2
        assert all(_JOIN not in str(r.get("item")) for r in target_rows)
        assert [r["outcome"] for r in target_rows if r["item"] == "points:skills.select"] == [
            "denied"
        ]
        assert oracle.calls == []

    def test_every_row_is_on_record_before_the_provider_is_asked(
        self, monkeypatch, keystone, oracle, sel_rows
    ):
        _install_policy(monkeypatch, {"enabled": True})
        keystone(True)
        seen: list[int] = []
        real_ask = oracle.ask

        async def _ask(state, questions):
            seen.append(len(sel_rows()))
            return await real_ask(state, questions)

        monkeypatch.setattr(oracle, "ask", _ask)
        assert _decide(_config()) is not None
        assert seen == [2]

    def test_each_row_is_written_between_two_reads_of_the_bracket(
        self, monkeypatch, keystone, oracle, sel_rows
    ):
        """A move before the write denies row by row; one during it still denies."""
        _install_policy(monkeypatch, {"enabled": True})
        keystone(True)
        at_read: list[int] = []
        real = capability._answer_generation

        def _reading():
            at_read.append(len(sel_rows()))
            return real()

        monkeypatch.setattr(capability, "_answer_generation", _reading)
        assert _decide(_config()) is not None
        # Each bracket: an opening read, the closing read before its row is written
        # (so a move denies it row by row), and one more read after the write.
        assert at_read == [0, 0, 1, 1, 1, 2]

    def test_a_target_check_that_raises_writes_its_rows_one_per_item(
        self, monkeypatch, keystone, oracle, sel_rows
    ):
        _install_policy(monkeypatch, {"enabled": True})
        keystone(True)
        real = capability._row_denied
        calls: list[str] = []

        def _row_denied(surface_key, scope, item="", **kwargs):
            calls.append(item)
            if item.startswith("endpoints:"):
                raise RuntimeError("boom")
            return real(surface_key, scope, item, **kwargs)

        monkeypatch.setattr(capability, "_row_denied", _row_denied)
        assert _decide(_config()) is None
        rows = sel_rows()
        assert rows[0]["item"].split(_JOIN) == _CONSENT_ITEMS
        assert all(_JOIN not in str(r.get("item")) for r in rows[1:])
        assert oracle.calls == []

    def test_a_check_outside_a_send_writes_one_row_per_item(self, monkeypatch, sel_rows):
        """The settings, route and runtime-resume checks keep main's rows."""
        _install_policy(monkeypatch, {"enabled": True})
        assert capability.is_decisions_denied(provider="jev") is False
        assert [r["item"] or r["scope"] for r in sel_rows()] == _CONSENT_ITEMS
        assert capability.targets_denied(point="memory.recall", model=None, endpoint=None) is False
        assert sel_rows()[-1]["item"] == "points:memory.recall"

    def test_a_policy_swap_inside_a_check_writes_every_row_by_itself(
        self, monkeypatch, keystone, oracle, sel_rows
    ):
        """Every item permitted, but the bracket moved: a denial, so no coalesced row."""
        _install_policy(monkeypatch, {"enabled": True})
        keystone(True)
        # The consent bracket's opening read sees one policy, its closing read the next.
        reads = iter([1])
        monkeypatch.setattr(capability, "_answer_generation", lambda: next(reads, 2))
        assert _decide(_config()) is None
        rows = sel_rows()
        assert [r["item"] or r["scope"] for r in rows][:2] == _CONSENT_ITEMS
        assert all(_JOIN not in str(r.get("item")) for r in rows)
        assert rows[-1]["outcome"] == "denied"
        assert oracle.calls == []

    def test_a_policy_swap_during_the_audit_write_sends_nothing(
        self, monkeypatch, keystone, oracle, sel_rows
    ):
        """The bracket is read again after the write, so the write holds no stale permit."""
        _install_policy(monkeypatch, {"enabled": True})
        keystone(True)
        # Opening and closing reads see one policy; the read after the write the next.
        reads = iter([1, 1])
        monkeypatch.setattr(capability, "_answer_generation", lambda: next(reads, 2))
        assert _decide(_config()) is None
        assert oracle.calls == []
        assert sel_rows()[-1]["outcome"] == "denied"

    def test_an_unconsented_install_writes_nothing(self, monkeypatch, keystone, oracle, sel_rows):
        _install_policy(monkeypatch, {"enabled": True})
        keystone(False)
        assert _decide(_config()) is None
        assert sel_rows() == []


# Selection: the provider route and the consent route


def _request(*, body=None):
    req = MagicMock()
    req.path = "/api/decisions/provider"
    store = {"app": "", "user": "owner-1"}
    req.get = lambda key, default=None: store.get(key, default)
    req.__contains__ = lambda _self, key: key in store
    req.__getitem__ = lambda _self, key: store[key]
    state = MagicMock()
    state.owner_id = "owner-1"
    req.app = {"state": state}
    req.json = AsyncMock(return_value=body if body is not None else {})
    return req


@pytest.fixture
def audit(monkeypatch):
    import kiro_crew.dashboard.handlers as handlers_pkg

    fake = MagicMock()
    monkeypatch.setattr(handlers_pkg, "sel", lambda: fake)
    return fake


def _provider_config() -> dict:
    from kiro_crew.config.loader import config_path

    path = config_path()
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return data.get("decisions", {}).get("provider", {})


async def _get() -> dict:
    from kiro_crew.dashboard.handlers.decisions import api_decisions_provider_get

    return json.loads((await api_decisions_provider_get(_request())).text)


async def _put(body) -> tuple[int, dict]:
    from kiro_crew.dashboard.handlers.decisions import api_decisions_provider_put

    resp = await api_decisions_provider_put(_request(body=body))
    return resp.status, json.loads(resp.text)


class TestTheProviderRoute:
    @pytest.mark.asyncio
    async def test_no_policy_permits_every_model(self, audit, monkeypatch):
        _install_policy(monkeypatch, None)
        payload = await _get()
        assert set(payload["provider_permitted"]) == set(capability.provider_ids())
        assert all(payload["provider_permitted"].values())
        assert payload["hosted_permitted"] is True

    @pytest.mark.asyncio
    async def test_an_allow_list_of_one_permits_that_one_only(self, audit, monkeypatch):
        _install_policy(monkeypatch, _allow("laya"))
        payload = await _get()
        permitted = {k for k, v in payload["provider_permitted"].items() if v}
        assert permitted == {"laya"}
        # The hosted default the list refuses reads as "No model", config untouched.
        assert payload["hosted_permitted"] is False
        assert payload["active"] == "none"
        assert payload["configured_endpoint"] == HOSTED

    @pytest.mark.asyncio
    async def test_the_off_switch_permits_no_model(self, audit, monkeypatch):
        _install_policy(monkeypatch, {"enabled": False})
        payload = await _get()
        assert not any(payload["provider_permitted"].values())

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("policy", "preset"),
        [(_deny("jev"), "jev"), (_allow("laya"), "plumb-4b"), ({"enabled": False}, "laya")],
    )
    async def test_a_refused_model_cannot_be_selected(self, audit, monkeypatch, policy, preset):
        _install_policy(monkeypatch, policy)
        status, body = await _put({"preset": preset})
        assert status == 403
        assert body["code"] == "decisions_capability_denied"
        assert "administrator" in body["error"]
        assert _provider_config() == {}, "a refused selection writes nothing"

    @pytest.mark.asyncio
    async def test_an_allowed_model_is_selected(self, audit, monkeypatch, runtime):
        _install_policy(monkeypatch, _allow("laya"))
        status, payload = await _put({"preset": "laya"})
        assert status == 200
        assert payload["active"] == "laya"
        assert ("activate", "laya", local_models.get("laya").default_port) in runtime.calls

    @pytest.mark.asyncio
    async def test_no_model_is_never_refused(self, audit, monkeypatch):
        _install_policy(monkeypatch, {"enabled": False})
        status, _ = await _put({"preset": "none"})
        assert status == 200
        assert _provider_config()["endpoint"] == local_models.ENDPOINT_NONE

    @pytest.mark.asyncio
    async def test_a_refused_sagemaker_endpoint_cannot_be_selected(self, audit, monkeypatch):
        pytest.importorskip("boto3")
        _install_policy(monkeypatch, _deny("sagemaker"))
        status, body = await _put(
            {"preset": "sagemaker", "endpoint_name": "decision-model-a", "region": "us-west-2"}
        )
        assert status == 403
        assert body["code"] == "decisions_capability_denied"
        assert _provider_config() == {}


class TestTheConsentRoute:
    @staticmethod
    async def _consent(body) -> tuple[int, dict]:
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

        resp = await api_decisions_consent_put(_request(body=body))
        return resp.status, json.loads(resp.text)

    @pytest.mark.asyncio
    async def test_consent_to_a_refused_model_is_refused(self, audit, monkeypatch, keystone):
        keystone(None)
        _install_policy(monkeypatch, _deny("jev"))
        status, body = await self._consent({"enabled": True, "endpoint": HOSTED})
        assert status == 403
        assert body["code"] == "decisions_capability_denied"
        # The list refuses this model only; every other model stays available.
        assert body["error"] == "this decision model is not allowed by your administrator"
        assert not keystone.path.exists(), "nothing is recorded for a refused model"

    @pytest.mark.asyncio
    async def test_the_off_switch_says_decision_models_are_off(self, audit, monkeypatch, keystone):
        keystone(None)
        _install_policy(monkeypatch, {"enabled": False})
        status, body = await self._consent({"enabled": True, "endpoint": HOSTED})
        assert status == 403
        assert body["error"] == "decision models are turned off by your administrator"

    @pytest.mark.asyncio
    async def test_turning_consent_off_is_never_refused(self, audit, monkeypatch, keystone):
        keystone(True)
        _install_policy(monkeypatch, _deny("jev"))
        status, body = await self._consent({"enabled": False})
        assert status == 200
        assert consent.is_enabled(consent.load_state()) is False

    @pytest.mark.asyncio
    async def test_the_get_reports_a_refused_model_as_not_sending(
        self, audit, monkeypatch, keystone
    ):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_get

        keystone(True)
        _install_policy(monkeypatch, _deny("jev"))
        body = json.loads((await api_decisions_consent_get(_request())).text)
        assert body["enabled"] is True, "the recorded consent is shown as it stands"
        assert body["permits"] is False, "and it sends nothing"
        # Named as a refusal, so the card does not read it as consent given for
        # another address and advise a switch-on the PUT would refuse.
        assert body["withdrawn"] is True
        # No point the refused model would answer reads as switched on. The wake
        # judge's small-model lane runs on the session's own provider, outside the list.
        on = [
            p["id"] for p in body["points"] if p["status"] == "active" and p["id"] != "nudge.wake"
        ]
        assert on == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verb", ["get", "put"])
    async def test_the_judge_llm_lane_stays_on_under_a_refused_model(
        self, audit, monkeypatch, keystone, verb
    ):
        """The list refuses the configured model, not the judge's LLM lane: that lane
        sends to the sessions' own provider and obeys the row alone, so its row is not
        reported off while it runs."""
        from kiro_crew.dashboard.handlers import decisions as handlers

        keystone(True)
        monkeypatch.setattr(handlers, "_llm_lane_available", lambda: True)
        _install_policy(monkeypatch, _deny("jev"))
        if verb == "get":
            body = json.loads((await handlers.api_decisions_consent_get(_request())).text)
        else:
            _status, body = await self._consent({"enabled": False})
        judge = next(p for p in body["points"] if p["id"] == "nudge.wake")
        assert judge["lane"] == "llm"
        assert judge["status"] == "active"
        # The row's off switch still binds it.
        _install_policy(monkeypatch, {"enabled": False})
        body = json.loads((await handlers.api_decisions_consent_get(_request())).text)
        judge = next(p for p in body["points"] if p["id"] == "nudge.wake")
        assert judge["status"] == "off"

    @pytest.mark.asyncio
    async def test_a_moved_address_is_not_a_refusal(self, audit, monkeypatch, keystone):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_get

        keystone(True, endpoint="https://elsewhere.example/v1/systemone")
        _install_policy(monkeypatch, None)
        body = json.loads((await api_decisions_consent_get(_request())).text)
        assert body["permits"] is False
        assert body["withdrawn"] is False


class TestTheRuntimeResume:
    def test_a_refused_preset_is_not_started(self, monkeypatch, runtime):
        from kiro_crew.config import live
        from kiro_crew.decisions import local_runtime

        laya = local_models.get("laya")
        endpoint = local_models.endpoint_for(laya.default_port)
        monkeypatch.setattr(live, "snapshot", lambda: _config(endpoint=endpoint, model=laya.model))
        _install_policy(monkeypatch, _deny("laya"))
        assert local_runtime.resume_configured() == ""
        assert runtime.calls == []
        _install_policy(monkeypatch, _deny("jev"))
        assert local_runtime.resume_configured() == "laya"


def _write_config_endpoint(endpoint: str) -> None:
    from kiro_crew.config.loader import config_path, update_config_locked

    def _mutate(data: dict) -> dict:
        data.setdefault("decisions", {})["provider"] = {"endpoint": endpoint}
        return data

    update_config_locked(config_path(), mutate=_mutate)


def _configure(monkeypatch, endpoint: str) -> None:
    """config.json names *endpoint*, and the live snapshot every handler reads says so.

    The consent handler reads the endpoint from the live snapshot alone, so writing
    the file without it would leave that handler on the hosted default.
    """
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig

    _write_config_endpoint(endpoint)
    cfg = KiroCrewConfig.load()
    assert cfg.decisions.provider.endpoint == endpoint
    monkeypatch.setattr(live, "snapshot", lambda: cfg)


#: Hand-written endpoints: the owner's own, so the list governs none of them, a near
#: copy of the hosted address and a SageMaker runtime URL included.
HAND_WRITTEN = [
    "https://proxy.example/v1/systemone",
    "http://127.0.0.1:9999/v1/systemone",
    "https://api.typesafe.ai/v1/systemone/",
    "https://runtime.sagemaker.us-west-2.amazonaws.com/endpoints/x/invocations",
]
HAND_WRITTEN_IDS = ["proxy", "loopback", "hosted-near-copy", "sagemaker-runtime-url"]
#: Lists that refuse every listed model, or allow only one.
LISTS = [_allow(), _allow("jev"), _deny("jev", *PRESET_IDS, "sagemaker")]
LIST_IDS = ["allow-none", "allow-jev", "deny-every-listed"]


class TestAHandWrittenEndpointIsTheOwners:
    """The ``providers`` list governs the listed models; an endpoint written by hand is
    not one of them, and only the row's off switch (and the ``endpoints`` list) reaches it.
    """

    @pytest.mark.parametrize("endpoint", HAND_WRITTEN, ids=HAND_WRITTEN_IDS)
    def test_it_has_no_list_id(self, endpoint):
        assert capability.provider_id(endpoint, "jev-latest") is None

    def test_only_the_exact_hosted_default_is_the_hosted_entry(self):
        assert capability.provider_id(HOSTED, "jev-latest") == capability.PROVIDER_HOSTED
        assert capability.provider_id(f"  {HOSTED}  ", "jev-latest") == capability.PROVIDER_HOSTED

    @pytest.mark.parametrize("policy", LISTS, ids=LIST_IDS)
    @pytest.mark.parametrize("endpoint", HAND_WRITTEN[:1], ids=HAND_WRITTEN_IDS[:1])
    def test_no_list_stops_it(self, monkeypatch, keystone, oracle, endpoint, policy):
        _install_policy(monkeypatch, policy)
        keystone(True, endpoint=endpoint)
        assert _decide(_config(endpoint=endpoint)) is not None
        assert len(oracle.calls) == 1

    def test_the_off_switch_still_stops_it(self, monkeypatch, keystone, oracle):
        endpoint = HAND_WRITTEN[0]
        _install_policy(monkeypatch, {"enabled": False})
        keystone(True, endpoint=endpoint)
        assert _decide(_config(endpoint=endpoint)) is None
        assert oracle.calls == []

    @pytest.mark.asyncio
    async def test_consent_to_it_is_not_refused_by_a_list(self, audit, monkeypatch, keystone):
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_put

        endpoint = HAND_WRITTEN[0]
        keystone(None)
        _configure(monkeypatch, endpoint)
        _install_policy(monkeypatch, _allow("jev"))
        resp = await api_decisions_consent_put(
            _request(body={"enabled": True, "endpoint": endpoint})
        )
        assert resp.status == 200, resp.text
        assert consent.consented_endpoint(consent.load_state()) == endpoint

    @pytest.mark.asyncio
    async def test_the_provider_read_reports_no_refusal_for_it(self, audit, monkeypatch):
        _configure(monkeypatch, HAND_WRITTEN[0])
        _install_policy(monkeypatch, _allow("jev"))
        payload = await _get()
        assert payload["active"] == "custom"
        assert "custom" not in payload["provider_permitted"]
        assert set(payload["provider_permitted"]) == set(capability.provider_ids())


class TestTheEditionSnippet:
    """An edition refusing the hosted provider refuses it alone, and nothing else."""

    def test_it_refuses_the_hosted_provider_and_allows_every_other(self, monkeypatch):
        _install_policy(monkeypatch, EDITION_DECISIONS)
        listed = capability.permitted_providers()
        assert listed.pop("jev") is False
        assert all(listed.values()), listed

    @pytest.mark.parametrize(
        "endpoint",
        [HOSTED, "https://api.typesafe.ai/v1/systemone/", "https://API.TYPESAFE.AI:443/v2/x"],
        ids=["exact", "trailing-slash", "other-spelling"],
    )
    def test_it_refuses_the_hosted_host_in_any_spelling(
        self, monkeypatch, keystone, oracle, endpoint
    ):
        _install_policy(monkeypatch, EDITION_DECISIONS)
        keystone(True, endpoint=endpoint)
        assert _decide(_config(endpoint=endpoint)) is None
        assert oracle.calls == []

    def test_it_leaves_an_address_of_the_owners_alone(self, monkeypatch, keystone, oracle):
        endpoint = "https://proxy.example/v1/systemone"
        _install_policy(monkeypatch, EDITION_DECISIONS)
        keystone(True, endpoint=endpoint)
        assert _decide(_config(endpoint=endpoint)) is not None
        assert len(oracle.calls) == 1

    def test_the_off_switch_snippet_refuses_every_model(self, monkeypatch):
        _install_policy(monkeypatch, {"enabled": False})
        assert not any(capability.permitted_providers().values())


@pytest.fixture
def bind_profiles(tmp_path, monkeypatch):
    """Write ``profiles/<surface>.json`` binding each surface to its ``decisions`` row."""
    from kiro_crew.platform import governance_profiles as gp

    profiles = tmp_path / "profiles"
    profiles.mkdir()
    monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)

    def _bind(rows: dict[str, dict]) -> None:
        for surface, decisions in rows.items():
            (profiles / f"{surface}.json").write_text(
                json.dumps(
                    {
                        "name": f"{surface}-profile",
                        "bind": {"type": "surface", "id": surface},
                        "capabilities": {"decisions": decisions},
                    }
                ),
                encoding="utf-8",
            )
        gp.reset_store()

    yield _bind
    gp.reset_store()


def _refuse_points(*points: str) -> dict:
    return {"scopes": {"points": {"mode": "deny", "deny": list(points)}}}


class TestAPointThePolicyRefuses:
    """The consent answer says of a refused point what ``decide`` does with its requests."""

    @staticmethod
    async def _read() -> dict:
        from kiro_crew.dashboard.handlers.decisions import api_decisions_consent_get

        return json.loads((await api_decisions_consent_get(_request())).text)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("enabled", [False, True])
    async def test_the_browser_row_says_that_it_is_refused(
        self, audit, monkeypatch, keystone, sel_rows, enabled
    ):
        keystone(enabled)
        _install_policy(monkeypatch, None)
        assert (await self._read())["browser_sends"]["outlines"] is True
        audited = len(sel_rows())
        _install_policy(monkeypatch, _refuse_points("browser.step"))
        body = await self._read()
        # What the switches allow stays said: another surface can still send it.
        assert body["browser_sends"]["outlines"] is True
        assert [r["id"] for r in body["points"] if r["status"] == "refused"] == ["browser.step"]
        # A display read: it is no request, so it leaves no row for the points it asked about.
        assert len(sel_rows()) == 2 * audited
        assert gate_mod._targets_denied(_config(), None, "browser.step", "jev-latest", "endpoint")

    @pytest.mark.asyncio
    async def test_the_row_answers_for_the_dashboard_alone(
        self, audit, monkeypatch, keystone, bind_profiles
    ):
        """The line names dashboard chats, since another surface can have its own rules."""
        keystone(True)
        _install_policy(monkeypatch, None)
        bind_profiles({"slack": _refuse_points("skills.select")})
        rows = {r["id"]: r["status"] for r in (await self._read())["points"]}
        assert rows["skills.select"] == "active"
        bind_profiles({"dashboard": _refuse_points("skills.select"), "slack": {}})
        rows = {r["id"]: r["status"] for r in (await self._read())["points"]}
        assert rows["skills.select"] == "refused"

    @pytest.mark.asyncio
    async def test_a_refused_host_refuses_every_point_but_the_small_model_s(
        self, audit, monkeypatch, keystone
    ):
        keystone(True)
        host = {"scopes": {"endpoints": {"mode": "deny", "deny": ["api.typesafe.ai"]}}}
        _install_policy(monkeypatch, host)
        rows = {r["id"]: r["status"] for r in (await self._read())["points"]}
        assert rows.pop("nudge.wake") != "refused"
        assert set(rows.values()) == {"refused"}


class TestStillSending:
    """``still_sending`` names the surfaces a model the dashboard refuses still sends from."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("policy", "profiles", "consented", "expected"),
        [
            (None, {"dashboard": _deny("jev")}, True, {"surfaces": [], "unbound": True}),
            (
                None,
                {"dashboard": _deny("jev"), "slack": {}},
                True,
                {"surfaces": ["slack"], "unbound": True},
            ),
            (
                _deny("jev"),
                {"dashboard": _deny("jev"), "slack": _deny("jev")},
                True,
                {"surfaces": [], "unbound": False},
            ),
            (None, {"dashboard": _deny("jev")}, False, None),
            (None, {"slack": _deny("jev")}, True, None),
        ],
        ids=[
            "unbound-only",
            "surface-permits",
            "policy-refuses",
            "no-consent",
            "no-refusal",
        ],
    )
    async def test_the_reading(
        self, audit, monkeypatch, keystone, bind_profiles, policy, profiles, consented, expected
    ):
        _install_policy(monkeypatch, policy)
        bind_profiles(profiles)
        keystone(True if consented else None)
        assert (await _get()).get("still_sending", "absent") == expected

    def test_the_per_surface_reads_write_no_sel_row(
        self, monkeypatch, keystone, bind_profiles, sel_rows
    ):
        from kiro_crew.dashboard.handlers.decisions_offers import still_sending

        _install_policy(monkeypatch, None)
        bind_profiles({"dashboard": _deny("jev"), "slack": {}})
        keystone(True)
        assert still_sending(_config()) == {"surfaces": ["slack"], "unbound": True}
        assert [r for r in sel_rows() if r.get("tool_name") == capability.AUDIT_TOOL] == []
        capability.denied_sides()
        assert sel_rows(), "the audited reads write through the seam this test watches"

    def test_every_surface_key_classifies_to_its_surface(self):
        from kiro_crew import sel

        assert {s: sel._infer_source(k) for s, k in capability.SURFACE_KEYS.items()} == {
            s: s for s in capability.SURFACE_KEYS
        }
        assert set(capability.SURFACE_KEYS) == set(sel.audit_sources()) - {
            "unknown",
            "host",
            "dashboard",
        }

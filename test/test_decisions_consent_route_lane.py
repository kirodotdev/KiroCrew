"""The consent payload's ``model.route`` row on the small-model lane.

Kept beside ``test_decisions_consent.py``, whose fixtures it reuses, because that file
is at the line cap.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from test_decisions_consent import (  # noqa: F401 -- fixtures requested by name
    _gate_module,
    _request,
    audit,
    ceiling,
    configured,
    governance_rows,
    keystone,
)

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KIRO
from kiro_crew.config.sections import DECISION_PROVIDER_ENDPOINT_DEFAULT as DEFAULT_ENDPOINT
from kiro_crew.decisions import consent, gate


@pytest.mark.asyncio
@pytest.mark.usefixtures("audit", "governance_rows")
async def test_model_route_llm_uses_the_hosted_ceiling_with_a_local_preset(
    keystone, configured, monkeypatch, ceiling  # noqa: F811 -- fixtures imported above
):
    """A denied local preset leaves the ``model.route`` small-model lane active."""
    from kiro_crew.dashboard.handlers import decisions as mod

    gate = _gate_module()
    endpoint = "http://127.0.0.1:8102/v1/systemone"
    configured(endpoint)
    monkeypatch.setattr(gate, "configured_provider_model", lambda config=None: "plumb-4b")
    monkeypatch.setattr(
        gate, "_lane_config", lambda config=None, point=None: SimpleNamespace(provider="llm")
    )
    monkeypatch.setattr(mod, "_llm_lane_available", lambda: True)
    ceiling(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "capabilities": {
                "decisions": {"enabled": True},
                "decisions_local": {"enabled": False},
            },
        }
    )
    keystone.write_text(json.dumps({"enabled": True, "endpoint": endpoint}), encoding="utf-8")
    request = _request()
    request.app["state"].sessions = SimpleNamespace(
        _configured_bg_backend_raw=lambda: ACP_BACKEND_KIRO,
        _bg_backend_supports_runtime=lambda: True,
    )

    rows = json.loads((await mod.api_decisions_consent_get(request)).text)["points"]
    by_id = {row["id"]: row for row in rows}
    assert by_id[gate.ROUTE_POINT]["lane"] == gate.LANE_LLM
    assert by_id[gate.ROUTE_POINT]["backend"] == "kiro"
    assert by_id[gate.ROUTE_POINT]["status"] == "active"
    assert by_id["skills.select"]["status"] == "off"


@pytest.mark.asyncio
@pytest.mark.usefixtures("audit", "governance_rows")
async def test_model_route_llm_is_off_when_no_model_is_selected(
    keystone, configured, monkeypatch  # noqa: F811 -- fixtures imported above
):
    from kiro_crew.dashboard.handlers import decisions as mod
    from kiro_crew.decisions.local_models import ENDPOINT_NONE

    gate = _gate_module()
    configured(ENDPOINT_NONE)
    monkeypatch.setattr(
        gate, "_lane_config", lambda config=None, point=None: SimpleNamespace(provider="llm")
    )
    monkeypatch.setattr(mod, "_llm_lane_available", lambda: True)
    keystone.write_text(json.dumps({"enabled": True, "endpoint": ENDPOINT_NONE}), encoding="utf-8")
    request = _request()
    request.app["state"].sessions = SimpleNamespace(
        _configured_bg_backend_raw=lambda: ACP_BACKEND_KIRO,
        _bg_backend_supports_runtime=lambda: True,
    )

    rows = json.loads((await mod.api_decisions_consent_get(request)).text)["points"]
    by_id = {row["id"]: row for row in rows}
    assert by_id[gate.ROUTE_POINT]["status"] == "off"


class TestConsentRevision:
    def test_save_enabled_moves_the_revision_for_each_consent_change(
        self, keystone  # noqa: F811 -- fixture imported above
    ) -> None:
        consent.save_enabled(
            True,
            endpoint=DEFAULT_ENDPOINT,
            history_budget_chars=10,
            tool_args=True,
        )

        before = consent.revision()
        consent.save_enabled(False, endpoint=DEFAULT_ENDPOINT)
        assert consent.revision() == before + 2

        consent.save_enabled(
            True,
            endpoint=DEFAULT_ENDPOINT,
            history_budget_chars=10,
            tool_args=True,
        )
        before = consent.revision()
        consent.save_enabled(
            consent.KEEP_ENABLED,
            endpoint=DEFAULT_ENDPOINT,
            history_budget_chars=consent.KEEP_HISTORY_BUDGET,
            tool_args=False,
        )
        assert consent.revision() == before + 2

        before = consent.revision()
        consent.save_enabled(
            consent.KEEP_ENABLED,
            endpoint=DEFAULT_ENDPOINT,
            history_budget_chars=5,
            tool_args=consent.KEEP_TOOL_ARGS,
        )
        assert consent.revision() == before + 2

    def test_rebind_moves_the_revision(
        self, keystone  # noqa: F811 -- fixture imported above
    ) -> None:
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT)
        before = consent.revision()

        assert consent.rebind_if_enabled("https://proxy.example/v1/systemone") is True
        assert consent.revision() == before + 2

    def test_a_refused_scope_write_moves_the_revision(
        self, keystone  # noqa: F811 -- fixture imported above
    ) -> None:
        consent.save_enabled(True, endpoint="https://proxy.example/v1/systemone")
        before = consent.revision()

        with pytest.raises(consent.ConsentEndpointMovedError):
            consent.save_enabled(
                consent.KEEP_ENABLED,
                endpoint=DEFAULT_ENDPOINT,
                tool_args=False,
            )
        assert consent.revision() == before + 2

    def test_the_revision_is_odd_during_the_rewrite(
        self,
        keystone,  # noqa: F811 -- fixture imported above
        monkeypatch,
    ) -> None:
        consent.save_enabled(True, endpoint=DEFAULT_ENDPOINT)
        before = consent.revision()
        seen_during_rewrite: list[int] = []
        real_rewrite = consent.rewrite_in_place

        def _rewrite(path, text) -> None:
            seen_during_rewrite.append(consent.revision())
            real_rewrite(path, text)

        monkeypatch.setattr(consent, "rewrite_in_place", _rewrite)
        consent.save_enabled(False, endpoint=DEFAULT_ENDPOINT)

        assert seen_during_rewrite == [before + 1]
        assert consent.revision() == before + 2

    def test_a_revoking_write_moves_the_authority_token_before_the_rewrite(
        self,
        keystone,  # noqa: F811 -- fixture imported above
        monkeypatch,
    ) -> None:
        keystone.write_text(
            json.dumps({"enabled": True, "endpoint": DEFAULT_ENDPOINT}), encoding="utf-8"
        )
        snapshot = object()
        monkeypatch.setattr(gate, "_snapshot", lambda: snapshot)
        token = gate._authority_token()
        unchanged_during_rewrite: list[bool] = []
        real_rewrite = consent.rewrite_in_place

        def _rewrite(path, text) -> None:
            unchanged_during_rewrite.append(gate._authority_unchanged(token))
            real_rewrite(path, text)

        monkeypatch.setattr(consent, "rewrite_in_place", _rewrite)
        consent.save_enabled(False, endpoint=DEFAULT_ENDPOINT)

        assert unchanged_during_rewrite == [False]
        assert consent.revision() % 2 == 0

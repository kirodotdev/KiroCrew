"""The shared small model: the user's pick for the active harness, then the
harness default, then the chat model last."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from kiro_crew import model_registry, small_model
from kiro_crew.acp.transport_errors import AcpError, AcpModelUnavailable
from kiro_crew.agent_parts import spec_build
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    model_registry_namespace,
)
from kiro_crew.config.sections import ROLE_MODEL_KEYS, small_role

CC_DEFAULT = spec_build._BACKGROUND_CC_MODEL


def _cfg(harness: str = ACP_BACKEND_KAS, chat: str = "chat-model", **picks: str) -> SimpleNamespace:
    roles = {small_role(h): m for h, m in picks.items()}
    return SimpleNamespace(
        agent=SimpleNamespace(acp_backend=harness, role_models=roles, model=chat)
    )


@pytest.fixture(autouse=True)
def _chat_default(_floor_monkeypatch):
    """No list is known; the chat default is the stub config's ``agent.model``."""
    _floor_monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", {})


def _serve(monkeypatch, harness: str, ids: list[str]) -> None:
    lists = dict(model_registry._ADVERTISED_MODELS)
    lists[model_registry_namespace(harness)] = ids
    monkeypatch.setattr(model_registry, "_ADVERTISED_MODELS", lists)


def _resolve(cfg, **kw):
    return small_model.resolve_small_model("test", cfg=cfg, **kw)


def test_every_known_harness_has_its_own_pick_key():
    from kiro_crew.agent_sdk.backends import ACP_BACKENDS_KNOWN
    from kiro_crew.config.sections import SMALL_MODEL_HARNESSES

    assert SMALL_MODEL_HARNESSES == tuple(sorted(b for b in ACP_BACKENDS_KNOWN if b))
    assert small_role(ACP_BACKEND_KAS) in ROLE_MODEL_KEYS
    assert small_role(ACP_BACKEND_CLAUDE) in ROLE_MODEL_KEYS
    assert small_role("") == small_role(ACP_BACKEND_KAS)


def test_the_user_pick_wins(monkeypatch):
    _serve(monkeypatch, ACP_BACKEND_KAS, ["auto", "picked"])
    choice = _resolve(_cfg(kas="picked"))
    assert (choice.model, choice.source, choice.fell_back_from) == ("picked", "pin", "")


def test_a_pick_is_trusted_while_no_list_is_known():
    assert _resolve(_cfg(kas="picked")).source == small_model.SOURCE_PIN


def test_a_pick_for_another_harness_is_not_read():
    choice = _resolve(_cfg(claude="cc-pick"))
    assert (choice.model, choice.source) == ("auto", small_model.SOURCE_DEFAULT)


def test_a_pick_the_list_drops_falls_back_to_the_harness_default(monkeypatch, caplog):
    _serve(monkeypatch, ACP_BACKEND_KAS, ["auto", "other"])
    with caplog.at_level(logging.WARNING, logger="kiro_crew.small_model"):
        choice = _resolve(_cfg(kas="gone"))
        _resolve(_cfg(kas="gone"))
    assert (choice.model, choice.source, choice.fell_back_from) == ("auto", "default", "gone")
    # One warning per change, not per call.
    mine = [r for r in caplog.records if r.name == "kiro_crew.small_model"]
    assert len([r for r in mine if "gone" in r.getMessage()]) == 1


def test_a_refused_pick_falls_back(monkeypatch):
    """A send that failed on the pick (not entitled) moves to the next step."""
    choice = _resolve(_cfg(kas="picked"), refused=["picked"])
    assert (choice.model, choice.source, choice.fell_back_from) == ("auto", "default", "picked")


CC_ALIASES = ["default", "opus", "opus[1m]", "sonnet", "sonnet[1m]", "haiku"]


def test_claude_code_default_is_its_constant_checked_on_its_list(monkeypatch):
    cfg = _cfg(harness=ACP_BACKEND_CLAUDE)
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda cls: cfg))
    assert _resolve(cfg).model == CC_DEFAULT  # no list known: today's answer
    _serve(monkeypatch, ACP_BACKEND_CLAUDE, ["default", CC_DEFAULT])
    assert (_resolve(cfg).model, _resolve(cfg).source) == (CC_DEFAULT, "default")
    # Claude Code advertises family aliases: the constant runs as the one the wire sends.
    _serve(monkeypatch, ACP_BACKEND_CLAUDE, CC_ALIASES)
    expected = model_registry.resolve_wire_model_id(
        CC_DEFAULT, model_registry_namespace(ACP_BACKEND_CLAUDE)
    )
    assert expected in CC_ALIASES
    assert (_resolve(cfg).model, _resolve(cfg).source) == (expected, "default")
    # No alias of the constant: the resolver falls to the chat model, but Claude
    # Code background agents keep the constant, never the chat model.
    _serve(monkeypatch, ACP_BACKEND_CLAUDE, ["default", "opus"])
    assert (_resolve(cfg).model, _resolve(cfg).source) == ("chat-model", "chat")
    assert spec_build._background_cc_model() == CC_DEFAULT


def test_the_chat_fallback_is_scoped_to_the_harness(monkeypatch):
    """The chat default is read in memory and scoped: a pin chosen for another
    harness reads as unset (the backend picks)."""
    _serve(monkeypatch, ACP_BACKEND_CODEX, ["gpt-a"])
    monkeypatch.setattr("kiro_crew.model_scope.pin_applies", lambda m, ns, advertised=None: False)
    monkeypatch.setattr(
        "kiro_crew.config.loader.resolve_effective_model",
        lambda *a, **k: pytest.fail("the chat fallback must not read files"),
    )
    assert _resolve(_cfg(harness=ACP_BACKEND_CODEX)).model == ""


def test_the_chat_model_is_last(monkeypatch):
    """Codex lists no ``auto``: the chat's own model, else the chat default."""
    _serve(monkeypatch, ACP_BACKEND_CODEX, ["gpt-a", "gpt-b"])
    cfg = _cfg(harness=ACP_BACKEND_CODEX)
    assert (_resolve(cfg, chat_model="this-chat").model, _resolve(cfg).source) == (
        "this-chat",
        "chat",
    )
    assert _resolve(cfg).model == "chat-model"
    _serve(monkeypatch, ACP_BACKEND_KAS, ["auto"])
    assert _resolve(_cfg(), refused=["auto"]).model == "chat-model"


def test_a_harness_switch_reads_the_new_harness_at_once(monkeypatch):
    _serve(monkeypatch, ACP_BACKEND_KAS, ["auto", "kas-pick"])
    _serve(monkeypatch, ACP_BACKEND_CLAUDE, ["default", "cc-pick"])
    picks = {"kas": "kas-pick", "claude": "cc-pick"}
    assert _resolve(_cfg(**picks)).model == "kas-pick"
    assert _resolve(_cfg(harness=ACP_BACKEND_CLAUDE, **picks)).model == "cc-pick"


def test_a_restart_answers_from_the_list_in_force_then(monkeypatch):
    """Nothing is kept between calls: a changed list changes the next answer."""
    _serve(monkeypatch, ACP_BACKEND_KAS, ["auto", "picked"])
    assert _resolve(_cfg(kas="picked")).source == "pin"
    _serve(monkeypatch, ACP_BACKEND_KAS, ["auto"])
    assert _resolve(_cfg(kas="picked")).source == "default"


def test_the_active_harness_is_the_background_backend(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.background_backend.background_backend_for", lambda agent, configured: "claude"
    )
    assert small_model.active_harness(_cfg()) == ACP_BACKEND_CLAUDE


def test_model_refused_reads_entitlement_and_unavailable():
    assert small_model.model_refused(AcpModelUnavailable("m", [], backend="kas"))
    unentitled = AcpError("x")
    unentitled.unentitled = True
    assert small_model.model_refused(unentitled)
    busy = AcpError("x")
    busy.model_unavailable = True
    assert small_model.model_refused(busy)
    assert not small_model.model_refused(AcpError("x"))
    assert not small_model.model_refused(RuntimeError("x"))


def test_the_claude_code_spec_reads_the_claude_code_pick(monkeypatch):
    cfg = _cfg(harness=ACP_BACKEND_KAS, claude="cc-pick")
    monkeypatch.setattr("kiro_crew.config.loader.KiroCrewConfig.load", classmethod(lambda cls: cfg))
    assert spec_build._background_cc_model() == "cc-pick"
    cfg.agent.role_models["background"] = "bg-pin"
    assert spec_build._background_cc_model() == "bg-pin"


def test_a_feature_setting_outranks_the_small_model(monkeypatch):
    cfg = _cfg(kas="small-pick")
    assert small_model.resolve_feature_model("dashboard_card", cfg=cfg).model == "small-pick"
    cfg.agent.role_models["background"] = "bg-pin"
    choice = small_model.resolve_feature_model("dashboard_card", cfg=cfg)
    assert (choice.model, choice.source) == ("bg-pin", "agent.role_models.background")


def test_a_qualified_background_pin_outranks_the_small_model():
    """The Background key accepts provider-qualified ids; the feature reads them."""
    cfg = _cfg(kas="small-pick")
    cfg.agent.role_models["background"] = "ollama/qwen3:8b"
    choice = small_model.resolve_feature_model("dashboard_card", cfg=cfg)
    assert (choice.model, choice.source) == ("ollama/qwen3:8b", "agent.role_models.background")


def test_a_wake_judge_setting_that_is_not_a_model_id_reads_as_unset():
    cfg = _cfg(kas="small-pick")
    cfg.decisions = SimpleNamespace(nudge_wake=SimpleNamespace(llm_model="not a model id!"))
    assert small_model.resolve_feature_model("wake_judge", cfg=cfg).model == "small-pick"


def test_settings_lists_every_feature_and_its_model_now(monkeypatch):
    from kiro_crew.dashboard.handlers.small_model import small_model_payload

    _serve(monkeypatch, ACP_BACKEND_KAS, ["auto", "other"])
    cfg = _cfg(kas="gone")
    cfg.decisions = SimpleNamespace(nudge_wake=SimpleNamespace(llm_model="auto"))
    payload = small_model_payload(cfg)
    assert payload["config_key"] == "agent.role_models.small_kas"
    assert (payload["pick"], payload["model"], payload["fell_back_from"]) == (
        "gone",
        "auto",
        "gone",
    )
    rows = {row["purpose"]: row for row in payload["features"]}
    assert set(rows) == {f.purpose for f in small_model.FEATURES}
    assert rows["wake_judge"]["model"] == "auto"
    assert rows["claude_code_background"]["harness"] == ACP_BACKEND_CLAUDE
    assert rows["claude_code_background"]["model"] == CC_DEFAULT

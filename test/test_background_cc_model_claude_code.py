"""A background agent on Claude Code starts on its stored ``cc_model``.

The background agents' kiro specs say ``model: auto``, which pins nothing on the
``claude_code`` namespace, so Claude Code would pick its own (costly) default.
The installer stores a cheap ``cc_model`` for each in the agent-state sidecar;
the session's model selection must read it when nothing else is pinned.
"""

from __future__ import annotations

import pytest

from kiro_crew import agent, agent_state
from kiro_crew import model_registry as mr
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.config.loader import AgentConfig, KiroCrewConfig

LITE = "kirocrew-lite"
HEARTBEAT = "kirocrew-heartbeat"


def _cfg(backend: str) -> KiroCrewConfig:
    return KiroCrewConfig(agent=AgentConfig(acp_backend=backend, model=""))


@pytest.fixture
def spec_model(monkeypatch):
    """Set the model every named agent's kiro spec carries; ``auto`` by default."""
    holder = {"model": "auto"}
    monkeypatch.setattr(
        KiroCrewConfig,
        "_resolve_named_agent_model",
        staticmethod(lambda _agent, agents_dir=None: holder["model"]),
    )
    return holder


@pytest.fixture
def advertised(monkeypatch):
    """The claude backend's advertised-model cache, cold unless a test fills it."""
    cache: dict[str, list[str]] = {}
    monkeypatch.setattr(mr, "_ADVERTISED_MODELS", cache)
    return cache


@pytest.mark.parametrize("name", [LITE, HEARTBEAT])
def test_unpinned_background_agent_starts_on_its_stored_cc_model(
    name, spec_model, advertised
) -> None:
    agent_state.set_cc_model(name, "sonnet")
    assert _cfg(ACP_BACKEND_CLAUDE).acp_effective_model(name, None) == "sonnet"


def test_stored_alias_is_sent_when_backend_lists_only_versioned_ids(spec_model, advertised) -> None:
    advertised["claude_code"] = ["global.anthropic.claude-sonnet-4-6[1m]"]
    agent_state.set_cc_model(LITE, "sonnet")
    assert _cfg(ACP_BACKEND_CLAUDE).acp_effective_model(LITE, None) == "sonnet"


def test_spec_pin_outranks_the_stored_cc_model(spec_model, advertised) -> None:
    spec_model["model"] = "opus"
    agent_state.set_cc_model(LITE, "sonnet")
    assert _cfg(ACP_BACKEND_CLAUDE).acp_effective_model(LITE, None) == "opus"


def test_caller_override_outranks_the_stored_cc_model(spec_model, advertised) -> None:
    agent_state.set_cc_model(LITE, "sonnet")
    assert _cfg(ACP_BACKEND_CLAUDE).acp_effective_model(LITE, "haiku") == "haiku"


@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
def test_kiro_family_keeps_auto(backend, spec_model, advertised) -> None:
    agent_state.set_cc_model(LITE, "sonnet")
    assert _cfg(backend).acp_effective_model(LITE, None) == ""


def test_no_stored_cc_model_keeps_auto_on_claude(spec_model, advertised) -> None:
    assert _cfg(ACP_BACKEND_CLAUDE).acp_effective_model(LITE, None) == ""


@pytest.mark.parametrize("alias", sorted(mr.CLAUDE_CODE_PASSTHROUGH_ALIASES))
def test_family_alias_passes_through_unadvertised_on_claude_code(alias, advertised) -> None:
    assert mr.to_provider_id(alias, "claude_code") == alias


def test_acp_namespace_still_folds_family_aliases(advertised) -> None:
    assert mr.to_provider_id("sonnet", "acp") == "claude-sonnet-4.6"


def test_default_background_cc_model_is_the_sonnet_alias(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        classmethod(lambda cls: KiroCrewConfig(agent=AgentConfig())),
    )
    assert agent._background_cc_model() == "sonnet"

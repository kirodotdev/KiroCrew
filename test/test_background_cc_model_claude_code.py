"""A background agent on Claude Code starts on the Background model's Claude Code spelling.

The background agents' kiro specs say ``model: auto``, which pins nothing on the
``claude_code`` namespace, so Claude Code would pick its own (costly) default, and
the session ladder would hand the heartbeat the chat model. The selection names
``background_cc_model`` instead, computed from the settings in memory.
"""

from __future__ import annotations

import pytest

from kiro_crew import agent, agent_state
from kiro_crew.acp_backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.config.loader import AgentConfig, KiroCrewConfig
from kiro_crew.session_parts.policy import _session_model

LITE = "kirocrew-lite"
HEARTBEAT = "kirocrew-heartbeat"


def _cfg(backend: str, *, model: str = "", background: str = "") -> KiroCrewConfig:
    role_models = {"background": background} if background else {}
    return KiroCrewConfig(
        agent=AgentConfig(acp_backend=backend, model=model, role_models=role_models)
    )


@pytest.fixture
def spec_model(monkeypatch):
    """Set the model every named agent's kiro spec carries; ``auto`` by default.

    The agent-state sidecar must not be read: the selection runs on the event loop.
    """
    holder = {"model": "auto"}
    monkeypatch.setattr(
        KiroCrewConfig,
        "_resolve_named_agent_model",
        staticmethod(lambda _agent, agents_dir=None: holder["model"]),
    )

    def _no_sidecar(_name):
        raise AssertionError("model selection read the agent-state sidecar")

    monkeypatch.setattr(agent_state, "get_cc_model", _no_sidecar)
    return holder


@pytest.mark.parametrize("name", [LITE, HEARTBEAT])
def test_unpinned_background_agent_starts_on_sonnet(name, spec_model) -> None:
    assert _cfg(ACP_BACKEND_CLAUDE, model="opus").acp_effective_model(name, None) == "sonnet"


def test_a_background_callers_auto_names_the_background_model(spec_model) -> None:
    # Memory consolidation passes "auto" (``background_session_model``).
    assert _cfg(ACP_BACKEND_CLAUDE).acp_effective_model(LITE, "auto") == "sonnet"


def test_a_concrete_background_role_pin_is_used(spec_model) -> None:
    cfg = _cfg(ACP_BACKEND_CLAUDE, background="haiku")
    assert cfg.acp_effective_model(LITE, "auto") == "haiku"


def test_spec_pin_outranks_the_background_fallback(spec_model) -> None:
    spec_model["model"] = "opus"
    assert _cfg(ACP_BACKEND_CLAUDE).acp_effective_model(LITE, None) == "opus"


def test_caller_override_outranks_the_background_fallback(spec_model) -> None:
    assert _cfg(ACP_BACKEND_CLAUDE).acp_effective_model(LITE, "haiku") == "haiku"


def test_a_custom_agent_without_a_pin_does_not_take_the_fallback(spec_model) -> None:
    assert _cfg(ACP_BACKEND_CLAUDE).acp_effective_model("my-helper", None) == ""


@pytest.mark.parametrize("backend", [ACP_BACKEND_KIRO, ACP_BACKEND_KAS])
def test_kiro_family_keeps_auto(backend, spec_model) -> None:
    assert _cfg(backend).acp_effective_model(LITE, "auto") == ""


def test_heartbeat_ladder_on_claude_code_skips_the_chat_model(spec_model) -> None:
    assert _session_model(_cfg(ACP_BACKEND_CLAUDE, model="opus"), HEARTBEAT) == "sonnet"


def test_heartbeat_ladder_on_kiro_is_unchanged(spec_model) -> None:
    assert _session_model(_cfg(ACP_BACKEND_KIRO, model="opus"), HEARTBEAT) == "opus"


def test_default_background_cc_model_is_the_sonnet_alias(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.config.loader.KiroCrewConfig.load",
        classmethod(lambda cls: KiroCrewConfig(agent=AgentConfig())),
    )
    assert agent._background_cc_model() == "sonnet"

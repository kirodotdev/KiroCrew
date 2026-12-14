"""Which harnesses load the session's agent themselves, read as a capability.

``cli_chat_context.CliSessionContext.first_message`` sends the typed text as it
is, without Crew's session context, only where the provider's backend has
``SessionCapabilities.harness_loads_agent_context``. The answers are pinned per
backend here: the one the old ``is_kiro_backend`` or ``is_kas_backend`` check
gave. The CLI turn itself is driven in ``test_cli_chat_context.py``.

``SessionCapabilities.loads_global_steering`` is the narrower half: a harness
that loads the global ``~/.kiro/steering`` tree itself, so a member's essential
context leaves its copy out (driven end to end in ``test_essential_delivery.py``).
"""

from __future__ import annotations

import pytest

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKENDS_KNOWN
from kiro_crew.agent_sdk.capabilities import capabilities_for, capabilities_of
from kiro_crew.providers.acp import AcpProvider


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_each_known_backend_keeps_its_answer(backend: str) -> None:
    provider = AcpProvider(acp_backend=backend)
    loads = capabilities_of(provider).harness_loads_agent_context
    assert loads is (provider.is_kiro_backend or provider.is_kas_backend)


def test_an_unknown_backend_does_not_load_the_agent_itself() -> None:
    caps = capabilities_for("some-harness-nobody-registered")
    assert caps.harness_loads_agent_context is False


def test_a_provider_with_no_capability_record_does_not_load_the_agent_itself() -> None:
    assert capabilities_of(object()).harness_loads_agent_context is False


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN))
def test_only_kas_loads_the_global_steering_tree_itself(backend: str) -> None:
    from kiro_crew.agent_sdk.drivers.acp import provider_label_for_backend
    from kiro_crew.context_assembly.member import harness_loads_global_steering

    expected = backend == ACP_BACKEND_KAS
    assert capabilities_for(backend).loads_global_steering is expected
    assert harness_loads_global_steering(provider_label_for_backend(backend)) is expected


@pytest.mark.parametrize("label", [None, "", "some-label-nobody-registered"])
def test_a_label_no_backend_carries_loads_no_global_steering(label: str | None) -> None:
    from kiro_crew.context_assembly.member import harness_loads_global_steering

    assert harness_loads_global_steering(label) is False
    assert capabilities_for("some-harness-nobody-registered").loads_global_steering is False


def test_a_relocated_kiro_home_keeps_the_essentials_copy(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KAS reads the Kiro home's tree, not the host one the essentials read."""
    from pathlib import Path

    from kiro_crew.agent_sdk.drivers.acp import provider_label_for_backend
    from kiro_crew.context_assembly.member import harness_loads_global_steering

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    kas = provider_label_for_backend(ACP_BACKEND_KAS)
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / ".kiro"))
    assert harness_loads_global_steering(kas) is True
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "elsewhere"))
    assert harness_loads_global_steering(kas) is False

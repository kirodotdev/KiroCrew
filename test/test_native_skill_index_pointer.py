"""A mapped agent on a harness that lists its skills gets Crew's short pointer, not a second index.

KAS offers an agent's ``skill://`` resources through its own skill tool before the
first prompt (``acp.kas_skill_scope``), so a full ``## Available Skills`` index from
Crew lists the same skills twice. ``inclusion.skill_parts`` asks
``SessionCapabilities.lists_skills_natively`` and sends the discovery pointer for a
mapped agent there, whatever ``skills.lazy_load`` says. An unmapped agent keeps
today's choice, and so does an agent the project checkout declares (KAS is not
handed its ``resources``) and kiro-cli, whose native view drops ``skill://`` resources.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew import context as ctx
from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS, ACP_BACKEND_KIRO
from kiro_crew.agent_sdk.drivers.acp import provider_label_for_backend
from kiro_crew.context_assembly import inclusion


def _discovery_only(
    provider_type: str | None,
    *,
    globs: list[str],
    lazy: bool,
    agent: str | None = None,
    project: str | None = None,
) -> bool:
    seen: dict[str, object] = {}

    class _Skills:
        def get_context(self, **kwargs):
            seen.update(kwargs)
            return ""

    inclusion.skill_parts(
        SimpleNamespace(skills=_Skills()),  # type: ignore[arg-type]
        globs=globs,
        project=project,
        caps=ctx._resolve_caps(None),
        lazy_skills=lazy,
        provider_type=provider_type,
        agent=agent,
    )
    return bool(seen["discovery_only"])


_MAPPED = ["skill:///home/u/.kiro/skills/*/SKILL.md"]


@pytest.mark.parametrize("lazy", [False, True])
def test_a_mapped_kas_agent_gets_the_pointer(lazy):
    assert _discovery_only(provider_label_for_backend(ACP_BACKEND_KAS), globs=_MAPPED, lazy=lazy)


def test_an_unmapped_kas_agent_keeps_the_index_lazy_load_asks_for():
    kas = provider_label_for_backend(ACP_BACKEND_KAS)
    assert not _discovery_only(kas, globs=[], lazy=True)
    assert _discovery_only(kas, globs=[], lazy=False)


@pytest.mark.parametrize("provider", [provider_label_for_backend(ACP_BACKEND_KIRO), None])
def test_other_harnesses_keep_the_index_a_mapping_or_lazy_load_asks_for(provider):
    assert not _discovery_only(provider, globs=_MAPPED, lazy=False)
    assert not _discovery_only(provider, globs=[], lazy=True)
    assert _discovery_only(provider, globs=[], lazy=False)


def test_a_kas_agent_from_the_project_checkout_keeps_the_index(tmp_path):
    agents = tmp_path / ".kiro" / "agents"
    agents.mkdir(parents=True)
    (agents / "folder-agent.json").write_text(
        json.dumps({"name": "folder-agent", "resources": ["skill://docs/skills/*/SKILL.md"]}),
        encoding="utf-8",
    )
    kas = provider_label_for_backend(ACP_BACKEND_KAS)
    assert not _discovery_only(
        kas, globs=_MAPPED, lazy=True, agent="folder-agent", project=str(tmp_path)
    )
    assert _discovery_only(kas, globs=_MAPPED, lazy=True, agent="other", project=str(tmp_path))

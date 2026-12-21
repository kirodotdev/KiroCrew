"""A member's essential snapshot leaves out the ``AGENTS.md`` its harness reads itself.

The steering load already skips ``<project>/AGENTS.md`` where the harness reads it
(``context_assembly.agent_spec.harness_reads_agents_md``); a member turn carries its
guides inside the essential snapshot instead, so the snapshot takes the same answer.
Driven through the real builder and a real Claude Code provider.
"""

import member_essential_context_helpers
import pytest

from kiro_crew.acp.types import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.backends import (
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD,
)
from kiro_crew.agent_sdk.drivers.acp import provider_label_for_backend
from kiro_crew.member_essential_context import documents_for_member
from kiro_crew.providers.acp import AcpProvider

AGENTS_RULE = "Project rules: run the review checks."
SOUL = "Project Soul: write with empathy."

env = member_essential_context_helpers.env
_close_skills_loaders = member_essential_context_helpers._close_skills_loaders


def _claude_provider(project, envelope: bool = True) -> AcpProvider:
    """A real Claude Code provider on *project*; *envelope* builds a session envelope
    with no ``settingSources``, so the session loads the project's memory files."""
    provider = AcpProvider(acp_backend=ACP_BACKEND_CLAUDE, work_dir=str(project), model="auto")
    if envelope:
        provider._client._claude_session_meta()
    return provider


def _turn(env, provider, *, fresh: bool) -> str:
    message, _ = env.builder.build_message(
        "hello",
        fresh,
        "dashboard:private",
        memory_store=env.store,
        member=env.member,
        agent="writer-template",
        project=str(env.project),
        context_provider=provider,
    )
    return message


@pytest.mark.parametrize("fresh", [True, False], ids=["session-start", "warm"])
@pytest.mark.parametrize(
    "memory",
    [{"CLAUDE.md": "See @AGENTS.md for the rules.\n"}, {".claude/CLAUDE.md": "@../AGENTS.md\n"}],
    ids=["root-import", "claude-dir-import"],
)
def test_claude_member_snapshot_leaves_out_the_agents_md_claude_md_imports(env, fresh, memory):
    for rel, body in memory.items():
        (env.project / rel).parent.mkdir(parents=True, exist_ok=True)
        (env.project / rel).write_text(body, encoding="utf-8")
    message = _turn(env, _claude_provider(env.project), fresh=fresh)
    assert "[V2 ESSENTIAL CONTEXT" in message
    assert AGENTS_RULE not in message
    assert message.count(SOUL) == 1


@pytest.mark.parametrize(
    "memory,envelope",
    [
        ({}, True),
        ({"CLAUDE.md": "# Project\n\nNo import here.\n"}, True),
        ({"CLAUDE.md": "See @AGENTS.md for the rules.\n"}, False),
    ],
    ids=["no-claude-md", "claude-md-without-import", "memory-files-not-loaded"],
)
def test_claude_member_snapshot_keeps_agents_md_claude_code_does_not_load(env, memory, envelope):
    for rel, body in memory.items():
        (env.project / rel).write_text(body, encoding="utf-8")
    message = _turn(env, _claude_provider(env.project, envelope), fresh=False)
    assert message.count(AGENTS_RULE) == 1


@pytest.mark.parametrize(
    "backend",
    sorted(
        {ACP_BACKEND_KIRO, ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE}
        | set(ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD)
    ),
)
def test_the_snapshot_follows_the_harness_label(env, backend):
    """With no provider evidence only a harness that reads ``AGENTS.md`` by label
    (``ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD``) drops it; even a Claude Code label keeps it."""
    (env.project / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    envelope = env.builder._build_v2_essentials(
        env.store,
        member=env.member,
        project=str(env.project),
        provider_type=provider_label_for_backend(backend),
    )
    expected = 0 if backend in ACP_BACKENDS_NATIVE_PROJECT_AGENTS_MD else 1
    assert envelope.count(AGENTS_RULE) == expected
    assert envelope.count(SOUL) == 1


def test_a_validation_pass_keeps_agents_md(env):
    """A profile validation measures the largest envelope, so it never drops a guide."""
    (env.project / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    envelope = env.builder._build_v2_essentials(
        env.store,
        member=env.member,
        project=str(env.project),
        provider_type=provider_label_for_backend(ACP_BACKEND_CODEX),
        profile_overrides={"preferences.md": "Validated preference."},
    )
    assert envelope.count(AGENTS_RULE) == 1


@pytest.mark.parametrize("inherits", [True, False])
@pytest.mark.parametrize("reads", [True, False])
def test_documents_for_member_lists_agents_md_only_when_inherited_and_not_read(
    env, inherits, reads
):
    names = [
        source.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
        for source, _body in documents_for_member(
            "writer-template",
            str(env.project),
            inherits_default_resources=inherits,
            harness_reads_agents_md=reads,
        )
    ]
    assert names.count("AGENTS.md") == (1 if inherits and not reads else 0)
    assert names.count("SOUL.md") == 1


_MIMO_FLAG = "MIMOCODE_DISABLE_PROJECT_CONFIG"


@pytest.mark.parametrize(
    ("flag", "held", "reads"),
    [
        (None, False, True),
        ("0", False, True),
        ("1", False, False),
        ("TRUE", False, False),
        ("1", True, True),
    ],
    ids=["unset", "zero", "set", "true-any-case", "set-on-a-held-folder"],
)
def test_mimocode_reads_agents_md_unless_the_operator_flag_stops_its_lookup(
    tmp_path, flag, held, reads
):
    """MiMo Code's lookup runs without the flag; with it, only a folder Crew holds gets
    the file back, seeded as ``instructions``."""
    from kiro_crew.agent_sdk.project_config_gate import mimocode_reads_project_agents_md

    if held:
        (tmp_path / "mimocode.json").write_text("{}", encoding="utf-8")
    env = {} if flag is None else {_MIMO_FLAG: flag}
    assert mimocode_reads_project_agents_md(str(tmp_path), env) is reads


@pytest.mark.parametrize(("flag", "expected"), [(None, 0), ("1", 1)], ids=["unset", "set"])
def test_a_mimocode_member_snapshot_keeps_agents_md_the_operator_flag_hides_from_mimo(
    env, monkeypatch, flag, expected
):
    """The snapshot takes ``harness_reads_agents_md``'s per-session answer for MiMo Code:
    with the operator's flag on a folder Crew does not hold, the file comes from Crew."""
    from kiro_crew.agent_sdk.backends import ACP_BACKEND_MIMOCODE

    monkeypatch.delenv(_MIMO_FLAG, raising=False)
    if flag is not None:
        monkeypatch.setenv(_MIMO_FLAG, flag)
    envelope = env.builder._build_v2_essentials(
        env.store,
        member=env.member,
        project=str(env.project),
        provider_type=provider_label_for_backend(ACP_BACKEND_MIMOCODE),
    )
    assert envelope.count(AGENTS_RULE) == expected
    assert envelope.count(SOUL) == 1

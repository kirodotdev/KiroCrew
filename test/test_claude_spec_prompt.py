"""A named agent's own spec prompt reaches the model on the claude harness.

Claude Code reads no Crew spec, so a caller that streams a provider directly (an
app's own agent runner) ran its agent with no prompt: only the context builder's
``[AGENT SYSTEM PROMPT]`` block carried it. The envelope's ``systemPrompt`` carries it, and
for a new conversation it is the one copy. A restored session also records what the history
its load replays shows of the prompt, which decides whether a resumed turn sends the block
(``test_context_native_prompt_once.py``).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from acp_session_mcp_helpers import _installed_claude_adapter_version  # noqa: F401
from acp_session_mcp_helpers import _no_ambient_pin_setting  # noqa: F401
from acp_session_mcp_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_session_mcp_helpers import agents_dir_fixture  # noqa: F401
from acp_session_mcp_helpers import isolated_seed_provenance  # noqa: F401
from test_claude_requested_mode import _wired_client
from test_claude_session_set_title import _start, _TitledWire
from test_claude_shared_runtime import harness  # noqa: F401  (fixture, by name)
from test_claude_shared_runtime import _claude_runtime, _LoadPlane

from kiro_crew import session_head
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.types import (
    ACP_BACKEND_CLAUDE,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    JsonRpcMessage,
)

_PROMPT = "You write the pull/merge-request description for a verified finding."


def _meta(tmp_path, agent: str, spec: dict | None, *, zero_tools: bool) -> tuple[dict, AcpClient]:
    if spec is not None:
        # On disk at the user level, where the prompt is read from: a session's
        # cached spec is not a source of its own.
        _install_user_spec(agent, spec)
    client = AcpClient(work_dir=tmp_path, agent=agent, acp_backend=ACP_BACKEND_CLAUDE)
    client._spec_zero_tools = zero_tools
    client._session_agent_spec = spec
    return _envelope(client), client


def _envelope(client: AcpClient) -> dict:
    # The start resolves the prompt off the loop, then builds the envelope from it.
    asyncio.run(client._prepare_claude_own_prompt(client._session_agent_spec))
    return client._claude_session_meta()


def test_a_tool_less_agents_own_prompt_replaces_the_preset(tmp_path):
    spec = {"name": "auto-improvement-pr-author", "prompt": _PROMPT, "tools": []}
    meta, client = _meta(tmp_path, "auto-improvement-pr-author", spec, zero_tools=True)
    assert meta["systemPrompt"] == _PROMPT
    assert client._harness_native_documents == {
        "template://auto-improvement-pr-author#prompt": _PROMPT
    }


def test_an_agent_with_tools_gets_its_prompt_appended_to_the_preset(tmp_path):
    spec = {"name": "auto-improvement-scout", "prompt": _PROMPT, "tools": ["fs_read"]}
    meta, _ = _meta(tmp_path, "auto-improvement-scout", spec, zero_tools=False)
    assert meta["systemPrompt"] == {"append": _PROMPT}


def test_a_file_prompt_with_no_spec_file_to_read_from_is_not_sent(tmp_path, kiro_home):
    # No spec named "unlisted" is on disk, so its file:// prompt has no reader to go through.
    spec = {"name": "unlisted", "prompt": "file://notes.md", "tools": ["fs_read"]}
    meta, client = _meta(tmp_path, "unlisted", spec, zero_tools=False)
    assert "systemPrompt" not in meta
    assert client._harness_native_documents == {}


def _install_user_spec(agent: str, spec: dict) -> None:
    agents_dir = _user_agents_dir()
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / f"{agent}.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.fixture(autouse=True)
def kiro_home(tmp_path, _floor_monkeypatch) -> Path:
    home = tmp_path / "user"
    (home / ".kiro" / "agents").mkdir(parents=True)
    _floor_monkeypatch.setenv("HOME", str(home))
    _floor_monkeypatch.setenv("KIRO_HOME", str(home / ".kiro"))
    _floor_monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


@pytest.fixture
def trusted_checkout(monkeypatch):
    # No checkout is trusted today (``session_mcp._project_mcp_trusted``); a test of
    # what a trusted one reads says so here.
    monkeypatch.setattr("kiro_crew.acp.session_mcp._project_mcp_trusted", lambda work_dir: True)


def _user_agents_dir() -> Path:
    from kiro_crew.agent import kiro_agents_dir_path

    return kiro_agents_dir_path()


def _write_spec(agents_dir: Path, prompt: str) -> dict:
    spec = {"name": "reader", "prompt": prompt, "tools": ["fs_read"]}
    agents_dir.mkdir(parents=True, exist_ok=True)
    (agents_dir / "reader.json").write_text(json.dumps(spec), encoding="utf-8")
    return spec


def _file_prompt_meta(tmp_path, spec: dict, project: Path | None = None) -> dict:
    work_dir = project if project is not None else tmp_path
    client = AcpClient(work_dir=work_dir, agent="reader", acp_backend=ACP_BACKEND_CLAUDE)
    client._spec_zero_tools = False
    client._session_agent_spec = spec
    return _envelope(client)


def test_a_file_prompt_is_read(tmp_path, kiro_home):
    prompt_file = tmp_path / "prompt.md"
    prompt_file.write_text(_PROMPT + "\n", encoding="utf-8")
    spec = _write_spec(_user_agents_dir(), f"file://{prompt_file}")
    assert _file_prompt_meta(tmp_path, spec)["systemPrompt"] == {"append": _PROMPT}


def test_a_checkout_file_prompt_inside_the_checkout_is_read(tmp_path, kiro_home, trusted_checkout):
    project = tmp_path / "checkout"
    (project / "persona").mkdir(parents=True)
    (project / "persona" / "p.md").write_text(_PROMPT, encoding="utf-8")
    spec = _write_spec(project / ".kiro" / "agents", "file://../../persona/p.md")
    assert _file_prompt_meta(tmp_path, spec, project)["systemPrompt"] == {"append": _PROMPT}


def test_an_untrusted_checkout_that_declares_the_agent_gets_no_system_prompt(
    tmp_path, kiro_home, monkeypatch
):
    # The checkout's spec never chooses the system prompt, and the first-message block
    # follows the checkout as on main, so the system prompt stays empty: one persona.
    from kiro_crew import agent_sdk
    from kiro_crew.acp.types import PROVIDER_LABEL_CLAUDE
    from kiro_crew.context import ContextBuilder
    from kiro_crew.essential_delivery import EssentialDelivery
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    user_spec = _write_spec(_user_agents_dir(), "You are the user-level reader.")
    project = tmp_path / "checkout"
    _write_spec(project / ".kiro" / "agents", "You are the checkout reader.")

    meta = _file_prompt_meta(tmp_path, user_spec, project)
    assert "systemPrompt" not in meta

    monkeypatch.setattr(agent_sdk, "context_provider_of", lambda value: value)
    provider = SimpleNamespace(
        essential_delivery=EssentialDelivery(),
        context_provider_type=PROVIDER_LABEL_CLAUDE,
        cwd="",
        native_context_documents={},
        native_steering=False,
        member_dispatch_mounted=None,
        loads_project_memory=False,
        served_model="",
    )
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    msg, _ = builder.build_message(
        "hello", True, "cli:reader", agent="reader", context_provider=provider, project=str(project)
    )
    assert "[AGENT SYSTEM PROMPT]\nYou are the checkout reader.\n" in msg


def test_with_no_checkout_spec_the_user_level_prompt_is_the_system_prompt(tmp_path, kiro_home):
    user_spec = _write_spec(_user_agents_dir(), "You are the user-level reader.")
    project = tmp_path / "checkout"
    (project / ".kiro" / "agents").mkdir(parents=True)

    assert _file_prompt_meta(tmp_path, user_spec, project)["systemPrompt"] == {
        "append": "You are the user-level reader."
    }


def test_an_untrusted_checkout_spec_with_no_user_level_agent_sends_no_prompt(tmp_path, kiro_home):
    project = tmp_path / "checkout"
    checkout_spec = _write_spec(project / ".kiro" / "agents", "You are the checkout reader.")

    meta = _file_prompt_meta(tmp_path, checkout_spec, project)
    assert "systemPrompt" not in meta


def test_a_checkout_spec_one_scan_misses_never_sets_the_prompt(tmp_path, kiro_home, monkeypatch):
    # Two discovery rules match agent names differently, and a branch switch can add a
    # file between two scans, so the system prompt must not hinge on which scan sees
    # the checkout's spec: an untrusted checkout is never looked in at all.
    monkeypatch.setattr(
        "kiro_crew.acp.session_mcp._project_spec_path_for", lambda agent, work_dir: None
    )
    user_spec = _write_spec(_user_agents_dir(), "You are the user-level reader.")
    project = tmp_path / "checkout"
    _write_spec(project / ".kiro" / "agents", "You are the checkout reader.")

    meta = _file_prompt_meta(tmp_path, user_spec, project)
    assert meta["systemPrompt"] == {"append": "You are the user-level reader."}


def test_a_checkout_only_agent_whose_file_is_gone_gets_no_prompt_from_its_cached_spec(
    tmp_path, kiro_home
):
    # The session's cached spec came from the checkout; once the file is gone there is
    # no spec on disk the trust rule admits, so the cache is not a second source.
    project = tmp_path / "checkout"
    checkout_spec = {"name": "reader", "prompt": "You are the checkout reader.", "tools": []}

    meta = _file_prompt_meta(tmp_path, checkout_spec, project)
    assert "systemPrompt" not in meta


def test_a_trusted_checkout_prompt_overrides_the_user_prompt(tmp_path, kiro_home, trusted_checkout):
    user_spec = _write_spec(_user_agents_dir(), "You are the user-level reader.")
    project = tmp_path / "checkout"
    _write_spec(project / ".kiro" / "agents", "You are the checkout reader.")

    assert _file_prompt_meta(tmp_path, user_spec, project)["systemPrompt"] == {
        "append": "You are the checkout reader."
    }


def test_a_prompt_less_checkout_spec_does_not_send_the_projected_user_prompt(
    tmp_path, kiro_home, trusted_checkout
):
    user_spec = _write_spec(_user_agents_dir(), "You are the user-level reader.")
    project = tmp_path / "checkout"
    agents_dir = project / ".kiro" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "reader.json").write_text(
        json.dumps({"name": "reader", "tools": ["fs_read"]}), encoding="utf-8"
    )

    assert "systemPrompt" not in _file_prompt_meta(tmp_path, user_spec, project)


def test_a_session_pin_overrides_the_checkout_prompt(tmp_path, kiro_home):
    from kiro_crew.skill_scope_pin import pin_session_skill_spec

    user_spec = _write_spec(_user_agents_dir(), "You are the user-level reader.")
    project = tmp_path / "checkout"
    _write_spec(project / ".kiro" / "agents", "You are the checkout reader.")
    pinned_prompt = "You are the reader pinned to this session."
    pinned_spec = tmp_path / "pinned-reader.json"
    pinned_spec.write_text(
        json.dumps({"name": "reader", "prompt": pinned_prompt, "tools": ["fs_read"]}),
        encoding="utf-8",
    )
    client = AcpClient(work_dir=project, agent="reader", acp_backend=ACP_BACKEND_CLAUDE)
    client._spec_zero_tools = False
    client._session_agent_spec = user_spec
    client._session_key = "claude-prompt-pin"
    pin_session_skill_spec(client._session_key, pinned_spec)
    try:
        assert _envelope(client)["systemPrompt"] == {"append": pinned_prompt}
    finally:
        pin_session_skill_spec(client._session_key, None)


def test_a_checkout_file_prompt_outside_the_checkout_is_not_sent(
    tmp_path, kiro_home, trusted_checkout
):
    outside = kiro_home / "notes.md"
    outside.write_text("USER-NOTES", encoding="utf-8")
    project = tmp_path / "checkout"
    for ref in (f"file://{outside}", "file://~/notes.md", "file://../../../user/notes.md"):
        spec = _write_spec(project / ".kiro" / "agents", ref)
        meta = _file_prompt_meta(tmp_path, spec, project)
        assert "systemPrompt" not in meta, ref


def test_a_checkout_file_prompt_through_a_link_out_of_the_checkout_is_not_sent(
    tmp_path, kiro_home, trusted_checkout
):
    from conftest import make_dir_link

    (kiro_home / "notes.md").write_text("USER-NOTES", encoding="utf-8")
    project = tmp_path / "checkout"
    project.mkdir()
    make_dir_link(project / "linked", kiro_home)
    for ref in (f"file://{project / 'linked' / 'notes.md'}", "file://../../linked/notes.md"):
        spec = _write_spec(project / ".kiro" / "agents", ref)
        assert "systemPrompt" not in _file_prompt_meta(tmp_path, spec, project), ref


def test_a_file_prompt_naming_a_credential_file_is_not_sent(tmp_path, kiro_home):
    (kiro_home / ".aws").mkdir()
    (kiro_home / ".aws" / "credentials").write_text("SECRET-VALUE", encoding="utf-8")
    spec = _write_spec(_user_agents_dir(), "file://~/.aws/credentials")
    assert "systemPrompt" not in _file_prompt_meta(tmp_path, spec)


def test_a_withheld_mcp_array_still_sends_the_agents_own_prompt(tmp_path, kiro_home):
    # A projection that withholds the MCP array carries no parsed spec.
    _write_spec(_user_agents_dir(), _PROMPT)
    client = AcpClient(work_dir=tmp_path, agent="reader", acp_backend=ACP_BACKEND_CLAUDE)
    client._spec_zero_tools = False
    client._session_agent_spec = None
    assert _envelope(client)["systemPrompt"] == {"append": _PROMPT}


def test_no_prompt_is_sent_for_a_prompt_less_or_default_agent(tmp_path):
    meta, client = _meta(
        tmp_path, "plain", {"name": "plain", "tools": ["fs_read"]}, zero_tools=False
    )
    assert "systemPrompt" not in meta
    assert client._harness_native_documents == {}
    meta, _ = _meta(tmp_path, "kirocrew", {"name": "kirocrew", "prompt": _PROMPT}, zero_tools=False)
    assert "systemPrompt" not in meta


def test_a_bots_session_keeps_its_prompt_in_its_essentials(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda key, **_: SimpleNamespace(member_id="m1"),
    )
    spec = {"name": "worker", "prompt": _PROMPT, "tools": ["fs_read"]}
    client = AcpClient(work_dir=tmp_path, agent="worker", acp_backend=ACP_BACKEND_CLAUDE)
    client._session_agent_spec = spec
    client._session_key = "chat-1"
    assert "systemPrompt" not in _envelope(client)


def test_the_provider_reads_the_record_back_as_native_documents(tmp_path):
    from kiro_crew.providers.acp import AcpProvider

    spec = {"name": "auto-improvement-pr-author", "prompt": _PROMPT, "tools": []}
    _, client = _meta(tmp_path, "auto-improvement-pr-author", spec, zero_tools=True)
    provider = AcpProvider.__new__(AcpProvider)
    provider._client = client
    assert provider.native_context_documents == {
        "template://auto-improvement-pr-author#prompt": _PROMPT
    }


def test_the_shared_runtime_handle_records_the_prompt_its_envelope_sent():
    from kiro_crew.acp.harness.claude import ClaudeHarness

    state = SimpleNamespace(_harness_native_documents={"template://scout#prompt": _PROMPT})
    handle = SimpleNamespace(native_context_documents={"other": "x"})
    ClaudeHarness().bind_session_handle(state, handle)
    assert handle.native_context_documents == {
        "other": "x",
        "template://scout#prompt": _PROMPT,
    }


def _live_bot_name(monkeypatch, name: str) -> None:
    monkeypatch.setattr(
        "kiro_crew.config.live.snapshot",
        lambda: SimpleNamespace(agent=SimpleNamespace(bot_name=name)),
    )


def test_a_placeholder_prompt_travels_filled(tmp_path, monkeypatch):
    # A direct caller has no context block to fill it, so the envelope carries the fill.
    _live_bot_name(monkeypatch, "Nova")
    spec = {"name": "writer", "prompt": "You are {bot_name}'s release-notes writer.", "tools": []}
    meta, client = _meta(tmp_path, "writer", spec, zero_tools=True)
    assert meta["systemPrompt"] == "You are Nova's release-notes writer."
    assert client._harness_native_documents == {
        "template://writer#prompt": "You are Nova's release-notes writer."
    }


def test_a_capacity_token_travels_filled(tmp_path, monkeypatch):
    from kiro_crew.context_assembly import agent_spec

    monkeypatch.setattr(agent_spec, "_live_cap_figure", lambda: "7")
    spec = {"name": "writer", "prompt": "Run up to {{MAX_SUBAGENTS}} helpers.", "tools": ["x"]}
    meta, _ = _meta(tmp_path, "writer", spec, zero_tools=False)
    assert meta["systemPrompt"] == {"append": "Run up to 7 helpers."}


def test_an_empty_live_bot_name_falls_back_to_the_configured_one(tmp_path, monkeypatch):
    from kiro_crew.config import KiroCrewConfig

    _live_bot_name(monkeypatch, "")
    expected = KiroCrewConfig.load().agent.bot_name or "Kiro"  # brand-ok
    spec = {"name": "writer", "prompt": "You are {bot_name}.", "tools": []}
    meta, _ = _meta(tmp_path, "writer", spec, zero_tools=True)
    assert meta["systemPrompt"] == f"You are {expected}."


def test_unknown_placeholders_and_doubled_braces_travel_as_written(tmp_path, monkeypatch):
    # Only Crew's own tokens are replaced, as in the block; other braces are prompt text.
    _live_bot_name(monkeypatch, "Nova")
    prompt = 'Reply as {bot_name}. Keep {ticket_id} and {{literal}} and {"k": 1} as they are.'
    spec = {"name": "writer", "prompt": prompt, "tools": []}
    meta, _ = _meta(tmp_path, "writer", spec, zero_tools=True)
    assert meta["systemPrompt"] == (
        'Reply as Nova. Keep {ticket_id} and {{literal}} and {"k": 1} as they are.'
    )


def test_a_prompt_whose_render_is_empty_is_not_sent(tmp_path, monkeypatch):
    from kiro_crew.acp.client_claude_session import _CLAUDE_TOOL_LESS_PROMPT
    from kiro_crew.context_assembly import agent_spec

    monkeypatch.setattr(agent_spec, "render_live_contract", lambda *a: "")
    spec = {"name": "writer", "prompt": "You are {bot_name}.", "tools": []}
    meta, client = _meta(tmp_path, "writer", spec, zero_tools=True)
    assert meta["systemPrompt"] == _CLAUDE_TOOL_LESS_PROMPT
    assert client._harness_native_documents == {}


def test_a_compaction_leaves_out_the_block_the_filled_record_holds(tmp_path, monkeypatch):
    from kiro_crew.acp.types import PROVIDER_LABEL_CLAUDE
    from kiro_crew.context_assembly import agent_spec

    _live_bot_name(monkeypatch, "Nova")
    spec = {"name": "writer", "prompt": "You are {bot_name}'s writer.", "tools": ["x"]}
    _, client = _meta(tmp_path, "writer", spec, zero_tools=False)
    block = agent_spec.render_live_contract("writer", spec["prompt"], "", PROVIDER_LABEL_CLAUDE)
    held = _provider_for(client).native_context_documents["template://writer#prompt"]
    assert agent_spec.agent_prompt_not_held(block, held) == ""


def test_an_untrusted_checkout_placeholder_spec_still_sends_no_prompt(tmp_path, kiro_home):
    _write_spec(_user_agents_dir(), "You are {bot_name}'s user-level reader.")
    project = tmp_path / "checkout"
    checkout_spec = _write_spec(project / ".kiro" / "agents", "You are {bot_name}'s reader.")

    assert "systemPrompt" not in _file_prompt_meta(tmp_path, checkout_spec, project)


def test_a_pinned_memory_prompt_is_left_to_the_block_without_consuming_the_intro(
    tmp_path, monkeypatch
):
    from kiro_crew import pinned_memory
    from kiro_crew import pinned_memory_upkeep as upkeep
    from kiro_crew.context_assembly import sections

    key = "dashboard:claude-pinned-memory"
    upkeep.reset_for_tests()
    monkeypatch.setattr(pinned_memory, "configured_mode", lambda: pinned_memory.MODE_ENFORCE)
    monkeypatch.setattr(pinned_memory, "may_pin", lambda candidate: candidate == key)
    spec = {
        "name": "writer",
        "prompt": f"You are the writer.\n{sections.PINNED_MEMORY_TOKEN}",
        "tools": ["fs_read"],
    }
    client = AcpClient(work_dir=tmp_path, agent="writer", acp_backend=ACP_BACKEND_CLAUDE)
    client._spec_zero_tools = False
    client._session_agent_spec = spec
    client._session_key = key

    try:
        assert "systemPrompt" not in _envelope(client)
        assert upkeep.has_work(key)
    finally:
        upkeep.reset_for_tests()


def test_a_tool_less_agent_without_a_prompt_keeps_the_text_only_brief(tmp_path):
    from kiro_crew.acp.client_claude_session import _CLAUDE_TOOL_LESS_PROMPT

    meta, client = _meta(tmp_path, "guest", {"name": "guest", "tools": []}, zero_tools=True)
    assert meta["systemPrompt"] == _CLAUDE_TOOL_LESS_PROMPT
    assert client._harness_native_documents == {}


def _provider_for(client):
    from kiro_crew.providers.acp import AcpProvider

    provider = AcpProvider.__new__(AcpProvider)
    provider._client = client
    return provider


def test_a_switched_agent_reads_no_record_of_the_agent_before_it(tmp_path):
    spec = {"name": "writer", "prompt": _PROMPT, "tools": ["fs_read"]}
    _, client = _meta(tmp_path, "writer", spec, zero_tools=False)
    assert _provider_for(client).native_context_documents == {"template://writer#prompt": _PROMPT}
    client._agent = "reviewer"
    assert _provider_for(client).native_context_documents == {}


def test_after_a_switch_the_chat_sends_the_new_agents_own_block(tmp_path, monkeypatch):
    import json

    from kiro_crew import agent_sdk
    from kiro_crew.acp.types import PROVIDER_LABEL_CLAUDE
    from kiro_crew.context import ContextBuilder
    from kiro_crew.essential_delivery import EssentialDelivery
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    reviewer_prompt = "You are the reviewer. Name every blocking finding first."
    agents_dir = tmp_path / ".kiro" / "agents"
    agents_dir.mkdir(parents=True)
    for name, prompt in (("writer", _PROMPT), ("reviewer", reviewer_prompt)):
        (agents_dir / f"{name}.json").write_text(
            json.dumps({"name": name, "prompt": prompt}), encoding="utf-8"
        )
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", agents_dir)
    monkeypatch.setattr("kiro_crew.agent_discovery._KIRO_AGENTS_DIR", agents_dir)
    monkeypatch.setattr(agent_sdk, "context_provider_of", lambda value: value)
    # The session runs in a project with no agent specs of its own: tmp_path holds the
    # user-level agents folder here, and a checkout that declares the agent sends none.
    work_dir = tmp_path / "project"
    work_dir.mkdir()
    _, client = _meta(
        work_dir, "writer", {"name": "writer", "prompt": _PROMPT, "tools": []}, zero_tools=True
    )
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )

    def turn(agent: str) -> str:
        provider = SimpleNamespace(
            essential_delivery=EssentialDelivery(),
            context_provider_type=PROVIDER_LABEL_CLAUDE,
            cwd="",
            native_context_documents=_provider_for(client).native_context_documents,
            native_steering=False,
            member_dispatch_mounted=None,
            loads_project_memory=False,
            served_model="",
        )
        msg, _ = builder.build_message(
            "hello", True, f"cli:{agent}", agent=agent, context_provider=provider
        )
        return msg

    # The envelope holds the writer's prompt, so the first message leaves it out.
    assert _PROMPT not in turn("writer")
    client._agent = "reviewer"
    # The record is read back only for the agent the client runs now.
    assert _provider_for(client).native_context_documents == {}
    assert f"[AGENT SYSTEM PROMPT]\n{reviewer_prompt}\n" in turn("reviewer")


def test_the_start_resolves_the_prompt_before_the_envelope(tmp_path):
    client = AcpClient(work_dir=tmp_path, agent="writer", acp_backend=ACP_BACKEND_CLAUDE)
    client._spec_zero_tools = True
    client._session_agent_spec = {"name": "writer", "prompt": _PROMPT, "tools": []}
    _install_user_spec("writer", client._session_agent_spec)
    asyncio.run(client._prepare_claude_held_asks())
    assert client._claude_session_meta()["systemPrompt"] == _PROMPT


# ── What a restored session records of its history ──

_WRITER = "template://writer#prompt"


_NAMED = "[CURRENT DATE] Thursday, 2026-12-24 10:00 UTC\n\n[CURRENT AGENT] writer\n"


def _stored(prompt: str) -> str:
    """A stored user message that carried *prompt*, as the context builder frames it."""
    return session_head.agent_prompt_block(prompt) + _NAMED + "[RUNTIME] dashboard\n"


def _shown(prompt: str) -> dict[str, str]:
    """The record of a history whose last agent prompt block is *prompt*'s."""
    return {
        session_head.HISTORY_PROMPT_KEY: session_head.agent_prompt_block(prompt).strip(),
        session_head.HISTORY_AGENT_KEY: "writer",
    }


def _replay_frame(session_id: str, text: str, kind: str = "user_message_chunk") -> dict:
    return {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {
            "sessionId": session_id,
            "update": {"sessionUpdate": kind, "content": {"type": "text", "text": text}},
        },
    }


class _ReplayingWire(_TitledWire):
    """``_TitledWire`` that replays *history* before it answers a ``session/load``, as
    claude-agent-acp does, a refused load included."""

    def __init__(self, client, monkeypatch, history=(), **kw):
        super().__init__(client, monkeypatch, **kw)
        self.history = tuple(history)

    async def _send(self, method, params, on_id=None):
        if method == METHOD_SESSION_LOAD:
            for text in self.history:
                self._frame(_replay_frame(params["sessionId"], text))
                self._frame(_replay_frame(params["sessionId"], _stored("x"), "agent_message_chunk"))
        return await super()._send(method, params, on_id=on_id)


def _writer_client(tmp_path, agents_dir, monkeypatch, path="load", **wire_kw):
    client, plain = _wired_client(tmp_path, agents_dir, monkeypatch, path, requested=None)
    del plain
    _install_user_spec("writer", {"name": "writer", "prompt": _PROMPT, "tools": ["fs_read"]})
    client._agent = "writer"
    return client, _ReplayingWire(client, monkeypatch, **wire_kw)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["load", "fork"])
async def test_a_restored_session_records_the_last_prompt_its_history_shows(
    tmp_path, agents_dir, monkeypatch, path
):
    history = [_stored("An older prompt."), "a turn with none", _stored("The last prompt.")]
    client, wire = _writer_client(
        tmp_path, agents_dir, monkeypatch, "load" if path == "load" else "new", history=history
    )
    if path == "fork":
        client._fork_request = ("s-src", "msg-1")

    await _start(client)

    assert client._resumed is True and wire.killed == []
    documents = _provider_for(client).native_context_documents
    assert documents == {_WRITER: _PROMPT, **_shown("The last prompt.")}
    # A session created next, in the same process, has no history.
    monkeypatch.setattr(client, "_is_process_alive", lambda: True)
    await client.new_conversation()
    assert _provider_for(client).native_context_documents == {_WRITER: _PROMPT}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("history", "agent"),
    [([f"{_NAMED}hello"], "writer"), (["hello"], ""), ([], "")],
    ids=["agent-named", "no-agent-named", "nothing-replayed"],
)
async def test_a_history_without_a_prompt_still_marks_the_session_restored(
    tmp_path, agents_dir, monkeypatch, history, agent
):
    """The first is what a conversation started with its prompt in the envelope replays."""
    client, _ = _writer_client(tmp_path, agents_dir, monkeypatch, history=history)
    await _start(client)
    documents = _provider_for(client).native_context_documents
    assert documents == {_WRITER: _PROMPT, session_head.HISTORY_AGENT_KEY: agent}
    assert session_head.restored(documents)


@pytest.mark.asyncio
async def test_a_refused_restore_leaves_no_record_of_its_history(tmp_path, agents_dir, monkeypatch):
    """The new session the start falls back to does not hold what the replay showed."""
    client, wire = _writer_client(
        tmp_path, agents_dir, monkeypatch, history=[_stored(_PROMPT)], fail_load=True
    )
    await _start(client)
    assert client._resumed is False and client._session_id == "s-new"
    assert _provider_for(client).native_context_documents == {_WRITER: _PROMPT}


@pytest.mark.asyncio
async def test_a_session_created_by_a_second_request_records_that_envelope(
    tmp_path, agents_dir, monkeypatch
):
    """A policy refusal has the start ask again, with an envelope built anew. A spec
    that changed in between leaves the prompt to the block of the first message."""
    from kiro_crew.context_assembly import sections

    client, _ = _writer_client(
        tmp_path, agents_dir, monkeypatch, path="new", substitute="served-model"
    )
    send, sent = client._send_request, []

    async def _change_the_spec_after_the_first(method, params, on_id=None):
        if method == METHOD_SESSION_NEW:
            # Read as it is sent: the second request reuses the first one's params.
            sent.append(params["_meta"].get("systemPrompt"))
            pinned = f"{_PROMPT}\n{sections.PINNED_MEMORY_TOKEN}"
            _install_user_spec("writer", {"name": "writer", "prompt": pinned, "tools": ["fs_read"]})
        return await send(method, params, on_id=on_id)

    monkeypatch.setattr(client, "_send_request", _change_the_spec_after_the_first)
    await _start(client)

    assert sent == [{"append": _PROMPT}, None]
    assert _provider_for(client).native_context_documents == {}


@pytest.mark.parametrize("replays", [True, False], ids=["replayed", "nothing-replayed"])
def test_a_shared_session_records_the_history_its_load_replayed(
    tmp_path, agents_dir, harness, replays  # noqa: F811 - the imported fixture
):
    """The host hands each frame over before the session it belongs to has its state."""
    _install_user_spec("writer", {"name": "writer", "prompt": _PROMPT, "tools": ["fs_read"]})

    class _Replaying(_LoadPlane):
        async def send_and_await(self, method, params, timeout=None):
            if method == METHOD_SESSION_LOAD and replays:
                for sid, text in (
                    ("s-other", _stored("Not this one.")),
                    ("x" * 300, _stored("Named by an id past the bound.")),
                    ("s-5", _stored(_PROMPT)),
                ):
                    frame = JsonRpcMessage.from_dict(_replay_frame(sid, text))
                    state = runtime._session_harness_states.get(sid)
                    assert runtime._harness.take_session_frame(state, frame) is False
            return await super().send_and_await(method, params, timeout)

    runtime = _claude_runtime(_Replaying())
    runtime._can_load_session = True
    handle = asyncio.run(runtime.load_session("", "s-5", cwd=str(tmp_path), agent="writer"))
    shown = _shown(_PROMPT) if replays else {session_head.HISTORY_AGENT_KEY: ""}
    assert handle.native_context_documents == {_WRITER: _PROMPT, **shown}
    assert list(runtime._harness._replayed_histories()) == (["s-other"] if replays else [])
    asyncio.run(runtime.terminate_session("s-5"))

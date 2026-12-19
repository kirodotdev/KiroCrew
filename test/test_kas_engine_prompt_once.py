"""On Kiro Crew's own KAS engine, an agent's own prompt reaches the model once.

The engine is handed the prompt on the ``customAgents`` definition. From KAS 0.66.58
it applies that prompt, so the runtime records it (``template://<agent>#prompt``) and
a Bot's first message keeps only the header of its ``#prompt`` essential document. An
engine below that release, or one whose release cannot be read, records nothing and
the message keeps the whole document. A default dashboard chat follows the same
release: from it the engine is sent the session head and the first message leaves the
head's blocks out, and below it the chat keeps them (kirodotdev/KiroCrew#41994). A spec
still pointing at the managed contract file is sent the managed stub on every route,
so the session-start block is that contract's one copy, and a person's own prompt that
carries Kiro Crew's placeholders is sent as that block renders it, so the block is left
out (kirodotdev/KiroCrew#13305).

The worker case and the default chat's first message are driven through the real
pieces: the engine route's own spawn plan, a real ``AcpRuntime`` session against a
stub engine and the real message builder (the worker's through the real essentials
delivery too). They are the module's two child processes; the other cases read the
spawn plan and the projection, which start none.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import member_essential_context_helpers
import pytest
from test_kas_mode_binding import (  # noqa: F401 - fixtures
    _fast_no_report_ceiling,
    crew_agent,
    mode_stub,
)
from test_session_head import (  # noqa: F401 - fixtures
    AGENT_BLOCK,
    KEY,
    RULES_BLOCK,
    TOOLS_BLOCK,
    _turn,
    fixed_readings,
)

from kiro_crew import session_head
from kiro_crew.acp import kas_bundle as acp_kas_bundle
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness.base import SpawnContext
from kiro_crew.acp.kas_pin import KAS_PIN_AL2_VERSION, KAS_PIN_VERSION
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    STOP_REASON_END_TURN,
    AcpEvent,
)
from kiro_crew.agent import _prompt_path
from kiro_crew.agent_parts.spec_build import _NATIVE_PROMPT_STUB

#: A test-owned home and a Bot whose essentials the builder renders.
env = member_essential_context_helpers.env

AGENT = "writer-template"
PERSONA = "You are the release reviewer. Read every changed file before you answer."
#: The release whose relay capture shows the prompt dropped (kiro-cli 2.32.0).
DROPPING_ENGINE = "0.66.43"


@pytest.mark.parametrize(
    ("version", "applies"),
    [
        (KAS_PIN_VERSION, True),
        (KAS_PIN_AL2_VERSION, True),
        ("0.66.58", True),
        ("0.66.57", False),
        (DROPPING_ENGINE, False),
        ("not-a-version", False),
        ("", False),
        (None, False),
    ],
)
def test_an_engine_applies_the_prompt_from_its_floor_release(version, applies):
    from kiro_crew.acp.kas_engine_prompt import engine_applies_agent_prompt

    assert engine_applies_agent_prompt(version) is applies


def _crews_own_engine(monkeypatch, tmp_path, version: str) -> None:
    """Route KAS spawns to Crew's own engine at *version*, run by the stub launcher."""
    engine = tmp_path / "engine"
    engine.mkdir()
    bundle = SimpleNamespace(
        version=version,
        node_version="22",
        # The launcher ``mode_stub`` writes, for a test that spawns; it ignores the argv.
        node_bin=tmp_path / "kiro-cli-stub",
        acp_server=engine / "acp-server.js",
        root=engine,
    )
    monkeypatch.setattr(kas_harness, "_bundle_route_selected", lambda: True)
    monkeypatch.setattr(acp_kas_bundle, "installed_bundle", lambda: bundle)
    monkeypatch.setattr(acp_kas_bundle, "engine_roots", lambda: [engine])
    monkeypatch.setattr(kas_harness, "ensure_engine_bundle_cache", lambda argv, **_kw: None)


async def _first_message_on_the_wire(env, runtime, handle) -> str:
    """The Bot's first message as the session's own delivery hands it to the send."""
    target = AcpSessionProvider(handle, runtime, owns_runtime=True)
    message = env.builder.build_message(
        "CURRENT_REQUEST",
        True,
        "dashboard:worker",
        memory_store=env.store,
        member=env.member,
        agent=AGENT,
        context_provider=target,
        project=str(env.project),
    )[0]
    sent: list[str] = []

    async def send(text):
        sent.append(text)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="Done")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN)

    async for _ in target.essential_delivery.stream(
        message, send, lambda: target.context_incarnation
    ):
        pass
    return sent[0]


@pytest.mark.skipif(sys.platform == "win32", reason="the stub launcher is a POSIX shell script")
@pytest.mark.asyncio
async def test_a_bots_worker_on_crews_own_engine_gets_its_inline_prompt_once(
    env, mode_stub, tmp_path, monkeypatch  # noqa: F811
):
    from kiro_crew.config.paths import kiro_agents_dir

    spec = json.dumps({"name": AGENT, "prompt": PERSONA})
    (env.project / ".kiro" / "agents" / f"{AGENT}.json").write_text(spec, encoding="utf-8")
    agents = kiro_agents_dir()
    agents.mkdir(parents=True, exist_ok=True)
    (agents / f"{AGENT}.json").write_text(spec, encoding="utf-8")
    monkeypatch.setattr("kiro_crew.agent.ensure_agent_materialized", lambda _a: True)
    # The stub starts no MCP server, so a default Crew server would never report.
    monkeypatch.setattr("kiro_crew.acp.default_crew_servers.DEFAULT_CREW_SERVERS", ())
    _crews_own_engine(monkeypatch, tmp_path, KAS_PIN_VERSION)
    runtime = AcpRuntime(
        work_dir=env.project,
        agent=AGENT,
        sandbox_mode="off",
        acp_backend=ACP_BACKEND_KAS,
        member_context=True,
    )
    try:
        await runtime.spawn()
        assert runtime._kas_engine_bundle is True
        handle = await runtime.create_session(cwd=env.project, agent=AGENT)
        wire_message = await _first_message_on_the_wire(env, runtime, handle)
    finally:
        await runtime.kill()
    seen = json.loads(mode_stub.read_text(encoding="utf-8"))
    (wire_prompt,) = [a["prompt"] for a in seen["injected"] if a["id"] == AGENT]
    # The engine holds the prompt as the agent's own, so the message repeats none.
    assert wire_prompt == PERSONA
    assert handle.native_context_documents.get(f"template://{AGENT}#prompt") == PERSONA
    assert PERSONA not in wire_message
    # The document is still named, so the model knows where its prompt came from.
    assert f"{AGENT}.json#prompt]" in wire_message


HEAD_KEYS = [session_head.AGENT_PROMPT_KEY, session_head.RULES_KEY, session_head.TOOL_NAMES_KEY]


def _default_agent_on_the_managed_stub(crew_agent) -> None:  # noqa: F811
    spec = json.loads((crew_agent / "kirocrew.json").read_text(encoding="utf-8"))
    spec["prompt"] = _NATIVE_PROMPT_STUB
    (crew_agent / "kirocrew.json").write_text(json.dumps(spec), encoding="utf-8")


@pytest.mark.parametrize(
    ("version", "key", "headed"),
    [
        (KAS_PIN_VERSION, KEY, True),
        (KAS_PIN_AL2_VERSION, KEY, True),
        ("0.66.58", KEY, True),
        ("0.66.57", KEY, False),
        (DROPPING_ENGINE, KEY, False),
        ("not-a-version", KEY, False),
        # The head's own gate holds on this route too: a key that is not a dashboard's.
        (KAS_PIN_VERSION, "cli:headed", False),
    ],
)
@pytest.mark.asyncio
async def test_a_default_chat_on_crews_own_engine_is_sent_its_head_from_the_floor_release(
    crew_agent, fixed_readings, tmp_path, monkeypatch, version, key, headed  # noqa: F811
):
    """An engine that applies a client prompt is sent the session head in the managed
    stub's place, as the relay is; an older or unreadable release is sent the stub, so
    the head's blocks stay in the first message."""
    _default_agent_on_the_managed_stub(crew_agent)
    _crews_own_engine(monkeypatch, tmp_path, version)
    harness = kas_harness.KasHarness()
    await harness.resolve_spawn(
        SpawnContext(
            agent="kirocrew", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path
        )
    )
    extras = await harness.session_extras("kirocrew", work_dir=str(tmp_path), session_key=key)
    (prompt,) = [a["prompt"] for a in extras.custom_agents if a["id"] == "kirocrew"]
    if headed:
        assert [block_key for block_key, _ in session_head.parse(prompt)] == HEAD_KEYS
    else:
        assert prompt == _NATIVE_PROMPT_STUB


@pytest.mark.skipif(sys.platform == "win32", reason="the stub launcher is a POSIX shell script")
@pytest.mark.asyncio
async def test_a_default_chat_on_crews_own_engine_gets_its_head_blocks_once(
    crew_agent, mode_stub, fixed_readings, tmp_path, monkeypatch  # noqa: F811
):
    """The head reaches the engine on ``session/new``, the session records its blocks,
    and the chat's first message then carries none of the three."""
    _default_agent_on_the_managed_stub(crew_agent)
    _crews_own_engine(monkeypatch, tmp_path, KAS_PIN_VERSION)
    runtime = AcpRuntime(
        work_dir=tmp_path / "wsh", agent="kirocrew", sandbox_mode="off", acp_backend=ACP_BACKEND_KAS
    )
    try:
        await runtime.spawn()
        assert runtime._kas_engine_bundle is True
        handle = await runtime.create_session(
            cwd=tmp_path / "wsh", agent="kirocrew", session_key=KEY
        )
        message = _turn(tmp_path, AcpSessionProvider(handle, runtime, owns_runtime=True))
    finally:
        await runtime.kill()
    seen = json.loads(mode_stub.read_text(encoding="utf-8"))
    (wire_prompt,) = [a["prompt"] for a in seen["injected"] if a["id"] == "kirocrew"]
    held = session_head.parse(wire_prompt)
    assert [block_key for block_key, _ in held] == HEAD_KEYS
    assert AGENT_BLOCK in wire_prompt and RULES_BLOCK in wire_prompt and TOOLS_BLOCK in wire_prompt
    assert {k: handle.native_context_documents.get(k) for k in HEAD_KEYS} == dict(held)
    assert AGENT_BLOCK not in message
    assert RULES_BLOCK not in message
    assert TOOLS_BLOCK not in message
    assert "[CURRENT DATE]" in message and "hello" in message


@pytest.mark.parametrize("where", ["current", "older-install"])
@pytest.mark.asyncio
async def test_a_spec_on_the_managed_pointer_is_sent_the_stub(
    crew_agent, tmp_path, monkeypatch, where  # noqa: F811
):
    """An owned member that kept the managed ``file://`` pointer: the wire carries the
    stub, not the contract file's raw text, and a pointer whose older install is gone
    names no unread prompt file, since the session does not run on that file."""
    pointer = (
        _prompt_path() if where == "current" else tmp_path / "gone" / ".kirocrew" / "prompt.md"
    )
    (crew_agent / "owned.json").write_text(
        json.dumps({"name": "owned", "prompt": f"file://{pointer}", "tools": ["fs_read"]}),
        encoding="utf-8",
    )
    _crews_own_engine(monkeypatch, tmp_path, KAS_PIN_VERSION)
    harness = kas_harness.KasHarness()
    await harness.resolve_spawn(
        SpawnContext(agent="owned", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path)
    )
    extras = await harness.session_extras(
        "owned", work_dir=str(tmp_path), session_key="dashboard:owned"
    )
    own = extras.custom_agents[0]
    assert (own["id"], own["prompt"]) == ("owned", _NATIVE_PROMPT_STUB)
    assert "prompt file" not in extras.withheld_credentials_notice


def test_only_the_sessions_own_entry_is_sent_the_stub():
    """A sub-agent target, or the engine's helper copied from the own entry, gets no
    session-start block, so each keeps the text it was projected with."""
    from kiro_crew.acp.kas_prompt import with_managed_stub

    spec = {"prompt": f"file://{_prompt_path()}"}
    own = {"id": "owned", "prompt": "contract text"}
    helper = {"id": "helper", "prompt": "contract text\n\nchild note"}
    target = {"id": "reviewer", "prompt": "You review."}
    unread = [Path("prompt.md")]
    sent = with_managed_stub([own, helper, target], "owned", spec, unread)
    assert sent == [{**own, "prompt": _NATIVE_PROMPT_STUB}, helper, target]
    assert unread == []
    # Led by another agent, or a spec with a prompt of its own: left as it is.
    for agents, spec_prompt in (([target], spec["prompt"]), ([own], "You are Kiro.")):
        kept = [Path("prompt.md")]
        assert with_managed_stub(agents, "owned", {"prompt": spec_prompt}, kept) is agents
        assert kept == [Path("prompt.md")]


#: A person's own persona that carries two of Kiro Crew's placeholders.
PLACEHOLDER_PERSONA = (
    "You are {bot_name}, the release-notes writer. Hand at most {{MAX_SUBAGENTS}} "
    "sub-agents one entry each."
)


@pytest.mark.parametrize("spelling", ["inline", "file"])
@pytest.mark.asyncio
async def test_a_persona_with_crews_placeholders_reaches_the_model_once_filled(
    crew_agent, tmp_path, monkeypatch, spelling  # noqa: F811
):
    """KAS is handed the persona as the session-start block renders it, so the block
    that would repeat it is left out and no placeholder reaches the model unfilled.
    The configured Bot name fills it where no config watcher runs (a CLI chat)."""
    from test_context_native_prompt_once import BLOCK, _kas_provider

    from kiro_crew import agent_sdk
    from kiro_crew import context as ctx
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.context import ContextBuilder
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    cfg = KiroCrewConfig()
    cfg.agent.bot_name = "Ada"
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda _cls, *a, **k: cfg))
    monkeypatch.setattr(ctx.live, "snapshot", lambda: None)
    persona = crew_agent / "writer.md"
    persona.write_text(PLACEHOLDER_PERSONA, encoding="utf-8")
    prompt = PLACEHOLDER_PERSONA if spelling == "inline" else f"file://{persona}"
    (crew_agent / "writer.json").write_text(
        json.dumps({"name": "writer", "prompt": prompt, "tools": ["fs_read"]}), encoding="utf-8"
    )
    # The message builder reads the same spec by name.
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.agent.KIRO_AGENTS_DIR", crew_agent)
    monkeypatch.setattr("kiro_crew.agent_discovery._KIRO_AGENTS_DIR", crew_agent)
    monkeypatch.setattr(agent_sdk, "context_provider_of", lambda value: value)
    _crews_own_engine(monkeypatch, tmp_path, KAS_PIN_VERSION)
    harness = kas_harness.KasHarness()
    await harness.resolve_spawn(
        SpawnContext(agent="writer", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path)
    )
    extras = await harness.session_extras(
        "writer", work_dir=str(tmp_path), session_key="cli:writer"
    )
    wire = extras.custom_agents[0]["prompt"]
    assert wire.startswith("You are Ada, the release-notes writer. Hand at most ")
    assert "{" not in wire
    # The runtime records that wire prompt; the session start, built as the CLI
    # builds it, then sends no copy.
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        bot_name=cfg.agent.bot_name,
    )
    msg, _ = builder.build_message(
        "hello",
        True,
        "cli:writer",
        agent="writer",
        context_provider=_kas_provider({"template://writer#prompt": wire}),
    )
    assert BLOCK not in msg
    assert "release-notes writer" not in msg


def test_only_the_own_entry_whose_block_repeats_it_is_sent_the_render(monkeypatch):
    """A sub-agent target and the engine's helper keep their text, and so does an own
    entry whose block already leaves its text out (no placeholder, or a shipped
    conductor's widget pointer), the default agent, and a Bot's own session, whose
    essentials compare the raw text."""
    from kiro_crew.acp.kas_prompt import with_rendered_prompt
    from kiro_crew.acp.types import PROVIDER_LABEL_KAS

    own = {"id": "writer", "prompt": PLACEHOLDER_PERSONA}
    helper = {"id": "helper", "prompt": PLACEHOLDER_PERSONA}
    target = {"id": "reviewer", "prompt": "You review for {bot_name}."}
    sent = with_rendered_prompt([own, helper, target], "writer", "cli:writer", PROVIDER_LABEL_KAS)
    assert sent[0]["id"] == "writer" and "{" not in sent[0]["prompt"]
    assert sent[1:] == [helper, target]
    for agents, agent in (
        ([target], "writer"),
        ([{"id": "writer", "prompt": PERSONA}], "writer"),
        ([{"id": "kirocrew-conductor", "prompt": PERSONA}], "kirocrew-conductor"),
        ([{"id": "kirocrew", "prompt": "You are {bot_name}."}], "kirocrew"),
    ):
        assert with_rendered_prompt(agents, agent, "dashboard:x", PROVIDER_LABEL_KAS) is agents
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda _key: SimpleNamespace(member_id="bot-1"),
    )
    kept = [own]
    assert with_rendered_prompt(kept, "writer", "dashboard:bot", PROVIDER_LABEL_KAS) is kept

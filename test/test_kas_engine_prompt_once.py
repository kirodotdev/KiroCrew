"""On Kiro Crew's own KAS engine, an agent's own prompt reaches the model once.

The engine is handed the prompt on the ``customAgents`` definition. From KAS 0.66.58
it applies that prompt, so the runtime records it (``template://<agent>#prompt``) and
a Bot's first message keeps only the header of its ``#prompt`` essential document. An
engine below that release, or one whose release cannot be read, records nothing and
the message keeps the whole document. The session head stays on the relay.

The worker case is driven through the real pieces: the engine route's own spawn
plan, a real ``AcpRuntime`` session against a stub engine, the real message builder
and the real essentials delivery. It is the module's one child process; the other
cases read the spawn plan and the projection, which start none.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import member_essential_context_helpers
import pytest
from test_kas_mode_binding import (  # noqa: F401 - fixtures
    _fast_no_report_ceiling,
    crew_agent,
    mode_stub,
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
    monkeypatch.setattr(kas_harness, "ensure_engine_bundle_cache", lambda argv: None)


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


@pytest.mark.asyncio
async def test_a_default_chat_on_crews_own_engine_keeps_its_head_in_the_message(
    crew_agent, tmp_path, monkeypatch  # noqa: F811
):
    """The engine applies a prompt, yet the session head is the relay's alone: the
    projection sends the managed stub as it is, so the head blocks stay in the message."""
    spec = json.loads((crew_agent / "kirocrew.json").read_text(encoding="utf-8"))
    spec["prompt"] = _NATIVE_PROMPT_STUB
    (crew_agent / "kirocrew.json").write_text(json.dumps(spec), encoding="utf-8")
    _crews_own_engine(monkeypatch, tmp_path, KAS_PIN_VERSION)
    harness = kas_harness.KasHarness()
    await harness.resolve_spawn(
        SpawnContext(
            agent="kirocrew", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path
        )
    )
    assert harness.agent_prompt_applied is True
    extras = await harness.session_extras(
        "kirocrew", work_dir=str(tmp_path), session_key="dashboard:headed"
    )
    (prompt,) = [a["prompt"] for a in extras.custom_agents if a["id"] == "kirocrew"]
    assert prompt == _NATIVE_PROMPT_STUB
    assert session_head.parse(prompt) == ()

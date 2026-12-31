# SPDX-License-Identifier: Apache-2.0
"""A crewmate's worker runs where a member chat loads its saved spec.

One test per backend family: a projecting host (its session MCP projection reads
the worker's own spec by the session), KAS (the per-session wire spec, unchanged)
and kiro-cli (refused: it cannot find the worker spec), plus the single-tool-limit
refusal for a crewmate whose file turns tools off, and the fix each harness refusal
names, which follows how the backend was chosen.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from kiro_crew import mate_worker
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_DEEPSEEK,
    ACP_BACKEND_KAS,
    ACP_BACKEND_KIRO,
    ACP_BACKEND_PI,
    ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS,
    ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS,
    ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS,
)
from kiro_crew.mate_worker import MATE_WORKER_AGENT

BASE = {
    "name": MATE_WORKER_AGENT,
    "prompt": "You are the worker.",
    "tools": ["fs_read", "@kirocrew-core"],
    "mcpServers": {"kirocrew-core": {"command": "kirocrew", "args": ["mcp", "core"]}},
}
PIXEL = {
    "name": "pixel",
    "tools": ["@jira"],
    "mcpServers": {"jira": {"command": "jira-mcp"}},
}


@pytest.fixture
def pixel_worker(tmp_path, monkeypatch):
    """``pixel``'s own file beside the worker base; its worker session is ``chat-9``."""
    from kiro_crew.config import paths as paths_mod

    mates = tmp_path / "mates"
    mates.mkdir()
    (mates / f"{MATE_WORKER_AGENT}.json").write_text(json.dumps(BASE), encoding="utf-8")
    (mates / "pixel.json").write_text(json.dumps(PIXEL), encoding="utf-8")
    monkeypatch.setattr(paths_mod, "mate_agents_dir", lambda: mates)
    monkeypatch.setattr(mate_worker, "mate_file_for_member", lambda member, config=None: "pixel")
    monkeypatch.setattr(mate_worker, "globally_disabled_refs", lambda names: [])
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda key: SimpleNamespace(member_id="pixel") if key == "dashboard:chat-9" else None,
    )
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_PROMPT_IN_CONTEXT", set())
    return mates


def _served_by(backend: str, *keys: str) -> None:
    """Record what the live provider of each worker session *keys* answers, as the
    allocation does."""
    from kiro_crew.acp_backends import ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT
    from kiro_crew.members_parts.member_sessions import note_crewmate_worker_prompt_channel

    for key in keys:
        note_crewmate_worker_prompt_channel(
            key, backend in ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT
        )


def test_a_projecting_host_mounts_the_crewmates_own_server_on_its_worker(pixel_worker):
    """claude reads this projection; the session picks the worker's spec."""
    from kiro_crew.acp.session_mcp import session_mcp_projection

    assert mate_worker.worker_kit_backend_refusal(ACP_BACKEND_CLAUDE) is None
    names = lambda p: {e.get("name") for e in p.servers}  # noqa: E731
    worker = session_mcp_projection(MATE_WORKER_AGENT, session_key="dashboard:chat-9")
    assert "jira" in names(worker)
    # Without the session the projection is the bare base every worker shares.
    assert "jira" not in names(session_mcp_projection(MATE_WORKER_AGENT))


@pytest.mark.parametrize("damage", ["missing", "malformed"])
def test_a_projecting_host_refuses_a_worker_whose_base_is_unreadable(pixel_worker, damage):
    """A worker never runs without its kit: with its base gone or unparseable the
    projection refuses, the way KAS's does, instead of mounting the control plane only."""
    from kiro_crew.acp.session_mcp import session_mcp_projection
    from kiro_crew.mate_worker import WorkerKitUnreadable

    base = pixel_worker / f"{MATE_WORKER_AGENT}.json"
    if damage == "missing":
        base.unlink()
    else:
        base.write_text("{not json", encoding="utf-8")
    with pytest.raises(WorkerKitUnreadable):
        session_mcp_projection(MATE_WORKER_AGENT, session_key="dashboard:chat-9")
    # Not a worker session: no kit to lose, so no refusal.
    session_mcp_projection(MATE_WORKER_AGENT)


def test_kas_keeps_the_per_session_wire_spec(pixel_worker):
    assert mate_worker.worker_kit_backend_refusal(ACP_BACKEND_KAS) is None
    spec = mate_worker.worker_session_spec(dict(BASE), "dashboard:chat-9")
    assert "jira" in spec["mcpServers"]


def test_a_stored_kiro_member_backend_runs_the_worker_on_kas():
    """The loader reads a stored ``kiro`` member backend as KAS (test_acp_backend_kas),
    and the worker takes that backend."""
    config = SimpleNamespace(agent=SimpleNamespace(member_acp_backend=ACP_BACKEND_KAS))
    assert mate_worker.crewmate_worker_backend(config) == ACP_BACKEND_KAS


def test_kiro_cli_cannot_carry_the_worker_and_refuses_it():
    """kiro-cli loads saved member specs but reads ``--agent`` off disk from
    ``~/.kiro/agents/``, where the worker spec is not, so a worker that lands there
    (KAS not selectable) is refused with a remedy naming the hosts that carry it."""
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.crewmate_harness import harness_label
    from kiro_crew.providers.acp import AcpProvider

    refusal = mate_worker.worker_kit_backend_refusal(ACP_BACKEND_KIRO)
    assert refusal is not None
    assert "change Settings → Agent Harness" in refusal
    assert harness_label(ACP_BACKEND_KAS) in refusal
    client = SimpleNamespace(backend=ACP_BACKEND_KIRO)
    assert AcpProvider.mate_worker_kit_supported.fget(SimpleNamespace(_client=client)) is False
    runtime = SimpleNamespace(acp_backend=ACP_BACKEND_KIRO)
    session = SimpleNamespace(_runtime=runtime)
    assert AcpSessionProvider.mate_worker_kit_supported.fget(session) is False
    runtime.acp_backend = ACP_BACKEND_CLAUDE
    assert AcpSessionProvider.mate_worker_kit_supported.fget(session) is True


def test_deepseek_refuses_the_worker_until_captured():
    """No live capture of a worker session yet, so deepseek is not in the kit set."""
    from kiro_crew.acp.session_provider import AcpSessionProvider

    refusal = mate_worker.worker_kit_backend_refusal(ACP_BACKEND_DEEPSEEK)
    assert refusal is not None and f"({ACP_BACKEND_DEEPSEEK})" in refusal
    session = SimpleNamespace(_runtime=SimpleNamespace(acp_backend=ACP_BACKEND_DEEPSEEK))
    assert AcpSessionProvider.mate_worker_kit_supported.fget(session) is False


# A refusal names the fix that applies: the harness a Bot's pin chose is moved by
# the pin, not by agent.member_acp_backend, and a KAS this host cannot serve is
# not a remedy.

KAS_GAP = "this kiro-cli does not offer engine v3"


def _pin_config(pin: str = "", member: str = ACP_BACKEND_KAS) -> SimpleNamespace:
    """A config as the worker's backend helpers read it: Bot ``pinbot`` pins *pin*."""
    return SimpleNamespace(
        agent=SimpleNamespace(member_acp_backend=member, kas_bundle=False),
        agents={"pinbot": SimpleNamespace(acp_backend=pin)},
    )


def _refusal(config: SimpleNamespace, crew: str) -> str | None:
    """The refusal of *crew*'s worker on the backend its config resolves it to."""
    backend = mate_worker.crewmate_worker_backend(config, crew)
    return mate_worker.worker_kit_backend_refusal(backend, config, crew)


def test_a_spawn_that_named_the_backend_is_told_to_name_another():
    """``spawn_run(backend=...)`` outranks the pin and the member route alike."""
    refusal = mate_worker.worker_kit_backend_refusal(
        ACP_BACKEND_DEEPSEEK, _pin_config(ACP_BACKEND_CLAUDE), "pinbot", requested=True
    )

    assert refusal is not None and "the backend its spawn named (deepseek)" in refusal
    assert "spawn it on one that does: claude, codex, kas" in refusal
    assert "agents.pinbot" not in refusal and "agent.member_acp_backend" not in refusal


def _store_pin(pin: str) -> None:
    """Store Bot ``pinbot`` with harness pin *pin* in this test's crew home."""
    from member_memory_helpers import write_member_home

    from kiro_crew.config import loader
    from kiro_crew.config.loader import config_dir

    doc = write_member_home(config_dir(), "pinbot")
    doc["agents"]["pinbot"]["acp_backend"] = pin
    (config_dir() / "config.json").write_text(json.dumps(doc), encoding="utf-8")
    loader._invalidate_config_cache()


def test_a_pinned_bots_chat_row_names_the_pin_not_the_member_setting(monkeypatch):
    """A Bot pinned to a harness that cannot load its saved spec is moved by the
    pin; without a pin the fix is a pin or Settings -> Agent Harness, and a chat
    started on a picked harness is told to start another."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})
    _store_pin("opencode")

    text = chat_runner._harness_unsupported_text("dashboard:member-pinbot")

    assert "pinbot is pinned to" in text and "(agents.pinbot.acp_backend)" in text
    assert "clear the pin" in text and "Capabilities page" in text
    assert "agent.member_acp_backend" not in text
    _store_pin("")
    unpinned = chat_runner._harness_unsupported_text("dashboard:member-pinbot")
    assert "in this bot's settings pick a harness that can (" in unpinned
    assert "change Settings → Agent Harness" in unpinned
    assert "agent.member_acp_backend" not in unpinned
    member_sessions.note_session_backend_pick("dashboard:member-pinbot", "opencode")
    picked = chat_runner._harness_unsupported_text("dashboard:member-pinbot")
    assert "start a new chat on a harness that can" in picked
    assert "this bot's settings" not in picked


@pytest.mark.asyncio
async def test_the_tool_limits_row_sends_a_bot_to_its_harness_setting(monkeypatch):
    """A bot's chat gets the bot's harness setting, its button and the ids of the
    harnesses its picker offers that carry the limits; a chat that picked its own
    harness gets the Settings step and no button. The text names no able harness."""
    from kiro_crew.crewmate_harness import harness_label
    from kiro_crew.dashboard.chat_turn import turn_failures
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})
    _store_pin("")
    exc = RuntimeError("capability_tool_limits_unsupported")

    text, meta = await turn_failures._tool_limits_row("dashboard:member-pinbot", exc)
    able = ["claude", "kas"]
    assert meta["member"] == "pinbot"
    assert "picked" not in meta["notice_args"]
    assert json.loads(meta["notice_args"]["harnesses"]) == able
    assert "In this bot's settings, pick another agent harness, then send" in text
    assert not any(harness_label(h) in text.split(". ", 1)[1] for h in able)

    member_sessions.note_session_backend_pick("dashboard:chat-7", ACP_BACKEND_CODEX)
    text, meta = await turn_failures._tool_limits_row("dashboard:chat-7", exc)
    # The removed Kiro CLI harness is not selectable, so no row names ``kiro``.
    assert "member" not in meta
    assert meta["notice_args"]["picked"] == 1
    assert json.loads(meta["notice_args"]["harnesses"]) == able
    assert "Pick another agent harness, then start a new chat." in text

    # A chat that is not a bot's own follows no bot setting, pick or not.
    text, meta = await turn_failures._tool_limits_row("dashboard:chat-8", exc)
    assert "member" not in meta
    assert meta["notice_args"]["picked"] == 1
    assert json.loads(meta["notice_args"]["harnesses"]) == able


@pytest.mark.asyncio
async def test_a_tool_limits_row_with_no_able_harness_carries_no_list(monkeypatch):
    """When no harness can be read the row carries no ``harnesses``: the card then
    names none."""
    from kiro_crew.dashboard.chat_turn import turn_failures
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})
    _store_pin("")
    # turn_failures runs on chat_runner's globals (its split keeps that patch seam).
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._tool_limits_harnesses", lambda *_a, **_k: []
    )
    _text, meta = await turn_failures._tool_limits_row(
        "dashboard:chat-8", RuntimeError("capability_tool_limits_unsupported")
    )
    assert "harnesses" not in meta["notice_args"]


@pytest.mark.asyncio
async def test_a_workers_tool_limits_row_names_the_worker_set(monkeypatch):
    """A crewmate's worker is judged on ``ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS``, so
    its row carries those harnesses (KAS alone here), not the wider member set."""
    from kiro_crew import members
    from kiro_crew.dashboard.chat_turn import turn_failures
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})
    monkeypatch.setattr(members, "_CREWMATE_WORKER_SLOTS", set())
    monkeypatch.setattr(members, "_CREWMATE_WORKER_MEMBERS", {})
    _store_pin("")
    members.note_crewmate_worker_session("dashboard:chat-9", "pinbot")
    exc = RuntimeError("capability_tool_limits_unsupported")

    _text, meta = await turn_failures._tool_limits_row("dashboard:chat-9", exc)
    assert json.loads(meta["notice_args"]["harnesses"]) == ["kas"]


def _en_notice(key: str, **fill: str) -> str:
    """The en card's copy for gatewayNotice *key*, filled, with straight apostrophes."""
    from pathlib import Path

    en = Path(__file__).resolve().parents[1] / "website/src/i18n/locales/en.json"
    text = json.loads(en.read_text(encoding="utf-8"))["pages"]["chat"]["gatewayNotice"][key]
    for name, value in fill.items():
        text = text.replace("{{" + name + "}}", value)
    return text.replace("\u2019", "'")


@pytest.mark.asyncio
async def test_the_tool_limits_row_text_is_the_en_card(monkeypatch):
    """The row's English is the en card's copy that names no harness."""
    from kiro_crew.dashboard.chat_turn import turn_failures
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})
    _store_pin("")
    exc = RuntimeError("capability_tool_limits_unsupported")
    prefix = "capability_tool_limits_unsupported: "

    text, meta = await turn_failures._tool_limits_row("dashboard:chat-8", exc)
    assert text == prefix + _en_notice(
        "capability_tool_limits_unsupported_picked", setting=str(meta["notice_args"]["setting"])
    )
    text, meta = await turn_failures._tool_limits_row("dashboard:member-pinbot", exc)
    assert text == prefix + _en_notice(
        "capability_tool_limits_unsupported", setting=str(meta["notice_args"]["setting"])
    )


def test_the_tool_limits_row_names_the_harness_the_session_runs_on(monkeypatch):
    """The ``capability_tool_limits_unsupported`` row names the harness, not the
    member setting a pin outranks, and a session's own pick outranks the pin."""
    from kiro_crew.crewmate_harness import harness_label
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_SESSION_BACKEND_PICKS", {})
    _store_pin(ACP_BACKEND_CODEX)

    assert chat_runner._chat_harness_name("dashboard:member-pinbot") == harness_label(
        ACP_BACKEND_CODEX
    )
    member_sessions.note_session_backend_pick("dashboard:member-pinbot", ACP_BACKEND_CLAUDE)
    assert chat_runner._chat_harness_name("dashboard:member-pinbot") == harness_label(
        ACP_BACKEND_CLAUDE
    )


def test_codex_carries_the_worker_kit(pixel_worker):
    """codex is in the kit set (codex/worker-kit-live.jsonl), and its mirror hands the
    session key down, so the worker's array mounts the crewmate's own server."""
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.acp_backends import ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT
    from kiro_crew.providers.acp import AcpProvider
    from kiro_crew.providers.mirrors.codex import codex_projection

    assert mate_worker.worker_kit_backend_refusal(ACP_BACKEND_CODEX) is None
    session = SimpleNamespace(_runtime=SimpleNamespace(acp_backend=ACP_BACKEND_CODEX))
    assert AcpSessionProvider.mate_worker_kit_supported.fget(session) is True
    assert AcpSessionProvider.mate_worker_prompt_in_context.fget(session) is True
    assert AcpSessionProvider.mate_worker_tool_limits_supported.fget(session) is False
    client = SimpleNamespace(backend=ACP_BACKEND_CODEX)
    assert AcpProvider.mate_worker_kit_supported.fget(SimpleNamespace(_client=client)) is True
    assert ACP_BACKEND_CODEX in ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT
    assert ACP_BACKEND_CODEX not in ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS

    def names(**kw):
        return {
            e.get("name") for e in codex_projection(MATE_WORKER_AGENT, **kw).params["mcpServers"]
        }

    assert "jira" in names(session_key="dashboard:chat-9")
    # Without the session the projection is the bare base every worker shares.
    assert "jira" not in names()


@pytest.mark.parametrize(
    "limits",
    [
        {"mcpServers": {"jira": {"command": "jira-mcp", "disabledTools": ["x"]}}},
        {"excludedTools": ["@jira/delete_issue"]},
        {"excludedTools": ["fs_write"]},
    ],
    ids=["disabledTools", "excluded-server-tool", "excluded-native-tool"],
)
def test_codex_refuses_a_tool_limited_worker(pixel_worker, limits):
    """Single-tool limits stay KAS-only: the codex projection refuses a worker whose
    crewmate's file sets any, on the very read it would build the worker from."""
    from kiro_crew.providers.mirrors.codex import codex_projection
    from kiro_crew.session_capabilities import CapabilityStartupError

    (pixel_worker / "pixel.json").write_text(json.dumps({**PIXEL, **limits}), encoding="utf-8")
    with pytest.raises(CapabilityStartupError) as refused:
        codex_projection(MATE_WORKER_AGENT, session_key="dashboard:chat-9")
    assert str(refused.value) == "capability_tool_limits_unsupported"


def test_codex_gets_the_crewmates_prompt_in_the_context_block(pixel_worker):
    """The codex mirror projects no spec prompt, so the block carries the worker's
    principles and the crewmate's prompt, as on claude."""
    from kiro_crew.context_assembly.agent_spec import _crewmate_worker_prompt
    from kiro_crew.mate_worker import mate_worker_prompt

    with_prompt = {**PIXEL, "prompt": "Follow the release SOP."}
    (pixel_worker / "pixel.json").write_text(json.dumps(with_prompt), encoding="utf-8")
    _served_by(ACP_BACKEND_CODEX, "dashboard:chat-9")
    block = _crewmate_worker_prompt(MATE_WORKER_AGENT, BASE["prompt"], "dashboard:chat-9")
    assert block == f"You are the worker.\n\n{mate_worker_prompt()}\n\nFollow the release SOP."


def _pi_worker_array(work_dir, key, monkeypatch, *, worker=True):
    """The ``session/new`` array Crew's own resolver composes for a pi session on the
    worker template under *key*, recorded as a crewmate's worker when *worker*."""
    from kiro_crew.acp.client import AcpClient
    from kiro_crew.members_parts import member_sessions

    monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_SLOTS", {"chat-9"} if worker else set())
    client = AcpClient(
        work_dir=work_dir, agent=MATE_WORKER_AGENT, acp_backend=ACP_BACKEND_PI, session_key=key
    )
    # The worker's execution record names its crewmate, so allocation marks it a member.
    client.member_context = bool(key)
    return client._resolve_session_mcp_servers()


def test_pi_carries_the_worker_kit(pixel_worker, tmp_path, monkeypatch):
    """pi is in the kit set (pi/worker-kit-live.jsonl): its own resolver mounts the
    crewmate's server on the worker's session, and nowhere else."""
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.acp_backends import ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT
    from kiro_crew.providers.acp import AcpProvider

    assert mate_worker.worker_kit_backend_refusal(ACP_BACKEND_PI) is None
    session = SimpleNamespace(_runtime=SimpleNamespace(acp_backend=ACP_BACKEND_PI))
    assert AcpSessionProvider.mate_worker_kit_supported.fget(session) is True
    assert AcpSessionProvider.mate_worker_prompt_in_context.fget(session) is True
    assert AcpSessionProvider.mate_worker_tool_limits_supported.fget(session) is False
    provider = SimpleNamespace(_client=SimpleNamespace(backend=ACP_BACKEND_PI))
    assert AcpProvider.mate_worker_kit_supported.fget(provider) is True
    assert AcpProvider.mate_worker_prompt_in_context.fget(provider) is True
    assert AcpProvider.mate_worker_tool_limits_supported.fget(provider) is False
    assert ACP_BACKEND_PI in ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT
    assert ACP_BACKEND_PI not in ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS

    def names(*args, **kw):
        return {e.get("name") for e in _pi_worker_array(tmp_path, *args, monkeypatch, **kw)}

    assert "jira" in names("dashboard:chat-9")
    # With no session, or a session whose record names no crewmate, it is the bare base.
    assert "jira" not in names("")
    assert "jira" not in names("dashboard:chat-7", worker=False)


@pytest.mark.parametrize(
    "limits",
    [
        {"mcpServers": {"jira": {"command": "jira-mcp", "disabledTools": ["x"]}}},
        {"excludedTools": ["@jira/delete_issue"]},
        {"excludedTools": ["@jira"]},
        {"excludedTools": ["fs_write"]},
    ],
    ids=["disabledTools", "excluded-server-tool", "excluded-server", "excluded-native-tool"],
)
def test_pi_refuses_a_tool_limited_worker_in_its_array(pixel_worker, tmp_path, monkeypatch, limits):
    """pi has no per-tool deny for a worker, so the read its array is built from
    refuses a worker whose crewmate's file sets single-tool limits, as codex's does,
    instead of mounting nothing and running the worker without its kit."""
    from kiro_crew.session_capabilities import CapabilityStartupError

    (pixel_worker / "pixel.json").write_text(json.dumps({**PIXEL, **limits}), encoding="utf-8")
    with pytest.raises(CapabilityStartupError) as refused:
        _pi_worker_array(tmp_path, "dashboard:chat-9", monkeypatch)
    assert str(refused.value) == "capability_tool_limits_unsupported"


def test_pi_refuses_a_worker_whose_file_sets_a_policy(pixel_worker, tmp_path, monkeypatch):
    """pi applies no ``hooks``, ``permissions`` or ``toolsSettings``, so the same read
    refuses a worker whose crewmate's file sets one, naming it, rather than running
    the worker without it."""
    from kiro_crew.mate_spec_policy import SpecPolicyUncarried

    hooks = {"preToolUse": [{"matcher": "execute_bash", "command": "audit-shell.sh"}]}
    with_hooks = {**PIXEL, "hooks": hooks}
    (pixel_worker / "pixel.json").write_text(json.dumps(with_hooks), encoding="utf-8")
    with pytest.raises(SpecPolicyUncarried) as refused:
        _pi_worker_array(tmp_path, "dashboard:chat-9", monkeypatch)
    assert refused.value.fields == ["hooks"]


def test_pi_gets_the_crewmates_prompt_in_the_context_block(pixel_worker):
    """pi reads no Crew spec prompt, so the block carries the worker's principles and
    the crewmate's prompt, as on claude and codex."""
    from kiro_crew.context_assembly.agent_spec import _crewmate_worker_prompt
    from kiro_crew.mate_worker import mate_worker_prompt

    with_prompt = {**PIXEL, "prompt": "Follow the release SOP."}
    (pixel_worker / "pixel.json").write_text(json.dumps(with_prompt), encoding="utf-8")
    _served_by(ACP_BACKEND_PI, "dashboard:chat-9")
    block = _crewmate_worker_prompt(MATE_WORKER_AGENT, BASE["prompt"], "dashboard:chat-9")
    assert block == f"You are the worker.\n\n{mate_worker_prompt()}\n\nFollow the release SOP."


def test_a_crewmate_turning_off_single_tools_names_the_server(pixel_worker):
    limited = {**PIXEL, "mcpServers": {"jira": {"command": "jira-mcp", "disabledTools": ["x"]}}}
    (pixel_worker / "pixel.json").write_text(json.dumps(limited), encoding="utf-8")
    assert mate_worker.crewmate_tool_limited_servers("pixel") == ("jira",)
    from kiro_crew.session_allocation_parts.get_or_create import _worker_tool_limited_servers

    assert _worker_tool_limited_servers("dashboard:chat-9") == ("jira",)


def test_a_crewmates_own_excluded_tools_count_as_limits(pixel_worker):
    """A copied kit keeps the template's ``excludedTools``; the mirrors drop that
    field, so a server or native tool it names refuses the worker there like
    ``disabledTools`` does."""
    from kiro_crew.session_allocation_parts.get_or_create import _worker_tool_limited_servers

    excluded = {**PIXEL, "excludedTools": ["@jira/delete_issue"]}
    (pixel_worker / "pixel.json").write_text(json.dumps(excluded), encoding="utf-8")
    assert mate_worker.crewmate_tool_limited_servers("pixel") == ("jira",)
    assert _worker_tool_limited_servers("dashboard:chat-9") == ("jira",)
    # A native tool the file excludes is a limit too: no mirror projects it.
    native = {**PIXEL, "excludedTools": ["fs_write"]}
    (pixel_worker / "pixel.json").write_text(json.dumps(native), encoding="utf-8")
    assert mate_worker.crewmate_tool_limited_servers("pixel") == ("fs_write",)
    whole = {**PIXEL, "excludedTools": ["@kirocrew-core"]}
    (pixel_worker / "pixel.json").write_text(json.dumps(whole), encoding="utf-8")
    assert mate_worker.crewmate_tool_limited_servers("pixel") == ("kirocrew-core",)
    muted = {
        **PIXEL,
        "mcpServers": {"jira": {"command": "jira-mcp", "disabled": True}},
        "excludedTools": ["@jira/delete_issue"],
    }
    (pixel_worker / "pixel.json").write_text(json.dumps(muted), encoding="utf-8")
    assert mate_worker.crewmate_tool_limited_servers("pixel") == ()


def test_kas_honours_a_workers_single_tool_limits_and_the_mirrors_refuse_them(pixel_worker):
    """KAS carries the limit as the worker spec's ``excludedTools``, so it is not refused;
    claude mounts servers whole, so a limited worker is refused there."""
    from kiro_crew.providers.base import LLMProvider

    limited = {**PIXEL, "mcpServers": {"jira": {"command": "jira-mcp", "disabledTools": ["x"]}}}
    (pixel_worker / "pixel.json").write_text(json.dumps(limited), encoding="utf-8")
    spec = mate_worker.worker_session_spec(dict(BASE), "dashboard:chat-9")
    assert "@jira/x" in spec["excludedTools"]
    assert ACP_BACKEND_KAS in ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS
    assert ACP_BACKEND_CLAUDE not in ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS
    # Opt-in: a provider that does not declare it refuses a limited worker.
    assert LLMProvider.mate_worker_tool_limits_supported.fget(object()) is False


def test_a_default_template_crewmate_adds_no_stub_to_the_block(pixel_worker, monkeypatch):
    """A crewmate copied from the default template keeps its native prompt stub,
    which the on-disk worker base opens with too. KAS's spec gains nothing from it,
    so claude's block gains nothing either: no stub text inside the block."""
    from kiro_crew.agent_parts.spec_build import _NATIVE_PROMPT_STUB
    from kiro_crew.context_assembly.agent_spec import _crewmate_worker_prompt
    from kiro_crew.mate_worker import mate_worker_prompt

    disk_base = {**BASE, "prompt": f"{_NATIVE_PROMPT_STUB}\n\n{mate_worker_prompt()}"}
    (pixel_worker / f"{MATE_WORKER_AGENT}.json").write_text(json.dumps(disk_base), encoding="utf-8")
    stub_file = {**PIXEL, "prompt": _NATIVE_PROMPT_STUB}
    (pixel_worker / "pixel.json").write_text(json.dumps(stub_file), encoding="utf-8")
    # KAS: the wire spec built from the on-disk base gains no prompt.
    kas = mate_worker.worker_session_spec(dict(disk_base), "dashboard:chat-9")
    assert kas["prompt"] == disk_base["prompt"]
    # claude: the block is the contract plus the principles, and nothing more.
    _served_by(ACP_BACKEND_CLAUDE, "dashboard:chat-9")
    block = _crewmate_worker_prompt(MATE_WORKER_AGENT, "The full contract.", "dashboard:chat-9")
    assert block == f"The full contract.\n\n{mate_worker_prompt()}"
    assert _NATIVE_PROMPT_STUB not in block


def test_the_agent_system_prompt_block_carries_the_crewmates_prompt(pixel_worker, monkeypatch):
    """claude gets the worker's contract only from the
    ``[AGENT SYSTEM PROMPT]`` block, so it carries the worker's own principles and
    the crewmate's prompt too, in the order the on-disk worker base has them."""
    from kiro_crew.context_assembly.agent_spec import _crewmate_worker_prompt
    from kiro_crew.mate_worker import mate_worker_prompt

    with_prompt = {**PIXEL, "prompt": "Follow the release SOP."}
    (pixel_worker / "pixel.json").write_text(json.dumps(with_prompt), encoding="utf-8")
    _served_by(ACP_BACKEND_CLAUDE, "dashboard:chat-9")
    block = _crewmate_worker_prompt(MATE_WORKER_AGENT, BASE["prompt"], "dashboard:chat-9")
    assert block == f"You are the worker.\n\n{mate_worker_prompt()}\n\nFollow the release SOP."
    # KAS's wire spec already carries both, so its block keeps the base.
    _served_by(ACP_BACKEND_KAS, "dashboard:chat-9")
    assert _crewmate_worker_prompt(MATE_WORKER_AGENT, BASE["prompt"], "dashboard:chat-9") == (
        BASE["prompt"]
    )
    # No session, or any other agent, keeps the prompt it was given.
    assert _crewmate_worker_prompt(MATE_WORKER_AGENT, BASE["prompt"], "") == BASE["prompt"]
    assert _crewmate_worker_prompt("pixel", "Own prompt.", "dashboard:chat-9") == "Own prompt."


@pytest.mark.parametrize("is_cc", [False, True])
def test_the_resolved_contract_block_carries_the_crewmates_prompt(
    pixel_worker, tmp_path, monkeypatch, is_cc
):
    """The worker is a default-named agent, so the block takes the default contract;
    the worker's own principles and the crewmate's prompt must still follow it on
    every provider branch, since the mirrored hosts project no spec prompt."""
    from kiro_crew import platform_compat
    from kiro_crew.context import ContextBuilder
    from kiro_crew.context_assembly.sections import STOP_OWN_PROCESS_RULE, windows_cron_section
    from kiro_crew.memory import MemoryStore
    from kiro_crew.skills import SkillsLoader

    # The shipped contract carries the stop rule, so no second copy follows the block.
    base = f"You are the worker.\n\n{STOP_OWN_PROCESS_RULE}"
    contract = tmp_path / "prompt.md"
    contract.write_text(base, encoding="utf-8")
    monkeypatch.setattr("kiro_crew.context._prompt_path", lambda **_kw: contract)
    with_prompt = {**PIXEL, "prompt": "Follow the release SOP."}
    (pixel_worker / "pixel.json").write_text(json.dumps(with_prompt), encoding="utf-8")
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )

    def resolve(session_key: str) -> str:
        return builder._resolve_agent_prompt(
            MATE_WORKER_AGENT,
            project=None,
            mode="",
            session_key=session_key,
            provider_type="claude_code" if is_cc else None,
            private_owner=False,
            session_start=True,
        )

    from kiro_crew.mate_worker import mate_worker_prompt

    _served_by(ACP_BACKEND_CLAUDE, "dashboard:chat-9", "dashboard:other")
    block = resolve("dashboard:chat-9")
    assert block.endswith(f"\n\n{mate_worker_prompt()}\n\nFollow the release SOP.")
    # A session with no crewmate record still runs the worker's own principles.
    other = resolve("dashboard:other")
    assert mate_worker_prompt() in other and "Follow the release SOP." not in other
    # On KAS the wire spec carries the worker's prompt; the block is the base alone.
    _served_by(ACP_BACKEND_KAS, "dashboard:chat-9")
    # Native Windows reads the stop rule in its own shell's words.
    expected = windows_cron_section(base) if platform_compat.IS_WINDOWS else base
    assert resolve("dashboard:chat-9") == expected


def _claude_worker_provider(key, backend=ACP_BACKEND_CLAUDE, **_kwargs):
    """A provider that answers the worker questions the way *backend*'s does."""
    from kiro_crew.acp_backends import ACP_BACKENDS_MATE_WORKER_KIT
    from kiro_crew.providers.base import LLMProvider

    class _ClaudeWorker(LLMProvider):
        def __init__(self) -> None:
            self.starts = 0

        async def start(self):
            self.starts += 1

        async def shutdown(self):
            pass

        async def stream(self, message):
            if False:
                yield None

        async def approve_tool(self, request_id, *, always=False):
            pass

        async def reject_tool(self, request_id):
            pass

        def context_usage_pct(self):
            return 0

        def is_process_alive(self):
            return False

        def is_alive(self):
            return False

        @property
        def mate_worker_kit_supported(self):
            return backend in ACP_BACKENDS_MATE_WORKER_KIT

        @property
        def mate_worker_prompt_in_context(self):
            from kiro_crew.acp_backends import ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT

            return backend in ACP_BACKENDS_MATE_WORKER_PROMPT_IN_CONTEXT

        @property
        def mate_worker_tool_limits_supported(self):
            return backend in ACP_BACKENDS_MATE_WORKER_TOOL_LIMITS

        @property
        def mate_worker_mcp_tool_limits_supported(self):
            return backend in ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS

        @property
        def mate_worker_native_tool_limits_supported(self):
            return backend in ACP_BACKENDS_MATE_WORKER_NATIVE_TOOL_LIMITS

    return _ClaudeWorker()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "limits",
    [
        {"mcpServers": {"jira": {"command": "jira-mcp", "disabledTools": ["x"]}}},
        {"excludedTools": ["@jira/delete_issue"]},
        {"excludedTools": ["fs_write"]},
        {"excludedTools": ["use_aws"]},
    ],
    ids=["disabledTools", "excluded-server-tool", "excluded-native-tool", "excluded-unmapped-tool"],
)
@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_PI])
async def test_the_allocation_refuses_a_tool_limited_worker_on_a_mirror(
    pixel_worker, tmp_path, monkeypatch, limits, backend
):
    """The allocation itself, not only its source: a worker whose crewmate's file
    turns off single tools is refused on codex and pi before anything starts, and on
    claude when a limit is a native tool its built-in table does not cover; claude
    starts a worker whose limits are MCP tools or mapped native tools, and the same
    worker with no limits starts on each."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.members_parts import member_sessions
    from kiro_crew.session import SessionManager
    from kiro_crew.session_capabilities import CapabilityStartupError

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setattr(member_sessions, "_CREWMATE_WORKER_SLOTS", set())
    record = SimpleNamespace(member_id="pixel", memory_mode="persistent")
    monkeypatch.setattr(
        "kiro_crew.execution_context.read_session_execution",
        lambda key, **_kw: record if key == "dashboard:chat-9" else None,
    )
    key = "dashboard:chat-9"
    member_sessions.note_crewmate_worker_session(key)
    (pixel_worker / "pixel.json").write_text(json.dumps({**PIXEL, **limits}), encoding="utf-8")
    made = []

    def factory(key, **kwargs):
        provider = _claude_worker_provider(key, backend, **kwargs)
        made.append(provider)
        return provider

    manager = SessionManager(KiroCrewConfig.load(), provider_factory=factory)
    unmapped = "use_aws" in limits.get("excludedTools", [])
    try:
        if backend in ACP_BACKENDS_MATE_WORKER_MCP_TOOL_LIMITS and not unmapped:
            await manager.get_or_create(key, agent=MATE_WORKER_AGENT, cwd=str(tmp_path))
            assert made and made[0].starts == 1
            return
        with pytest.raises(CapabilityStartupError) as refused:
            await manager.get_or_create(key, agent=MATE_WORKER_AGENT, cwd=str(tmp_path))
        assert str(refused.value) == "capability_tool_limits_unsupported"
        assert made and made[0].starts == 0
        assert not manager.has_session(key)
        # The same worker with no limits starts.
        (pixel_worker / "pixel.json").write_text(json.dumps(PIXEL), encoding="utf-8")
        await manager.get_or_create(key, agent=MATE_WORKER_AGENT, cwd=str(tmp_path))
        assert made[-1].starts == 1
        # The allocation recorded the live provider's prompt channel for this session.
        assert member_sessions.crewmate_worker_prompt_in_context(key)
    finally:
        await manager.close_all(drain_timeout=0)


@pytest.mark.parametrize(
    "started_on, flipped_to",
    [(ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS), (ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE)],
    ids=["claude-then-config-kas", "kas-then-config-claude"],
)
def test_the_prompt_channel_follows_the_live_provider_not_the_config(
    pixel_worker, monkeypatch, started_on, flipped_to
):
    """A worker started on one backend keeps that backend's channel after
    ``agent.member_acp_backend`` changes: the re-injected block after a compaction is
    the one the start built (claude: both prompts; KAS: the base alone)."""
    from kiro_crew.context_assembly.agent_spec import _crewmate_worker_prompt
    from kiro_crew.mate_worker import mate_worker_prompt

    with_prompt = {**PIXEL, "prompt": "Follow the release SOP."}
    (pixel_worker / "pixel.json").write_text(json.dumps(with_prompt), encoding="utf-8")
    key = "dashboard:chat-9"
    provider = SimpleNamespace(_runtime=SimpleNamespace(acp_backend=started_on))
    from kiro_crew.acp.session_provider import AcpSessionProvider
    from kiro_crew.members_parts.member_sessions import note_crewmate_worker_prompt_channel

    note_crewmate_worker_prompt_channel(
        key, AcpSessionProvider.mate_worker_prompt_in_context.fget(provider)
    )
    at_start = _crewmate_worker_prompt(MATE_WORKER_AGENT, BASE["prompt"], key)
    monkeypatch.setattr(mate_worker, "crewmate_worker_backend", lambda *_a: flipped_to)
    after_compaction = _crewmate_worker_prompt(MATE_WORKER_AGENT, BASE["prompt"], key)
    assert after_compaction == at_start
    if started_on == ACP_BACKEND_CLAUDE:
        assert mate_worker_prompt() in at_start and "Follow the release SOP." in at_start
    else:
        assert at_start == BASE["prompt"]


def test_the_projection_refuses_limits_added_after_the_allocation_check(pixel_worker):
    """The allocation's limit check and the projection read the crewmate file apart.
    An edit landing between them must still refuse on claude: the projection judges
    the limits on the very read it builds the worker from. KAS, which honours the
    limits, builds the spec."""
    from kiro_crew.acp.session_mcp import session_mcp_projection
    from kiro_crew.session_allocation_parts.get_or_create import _worker_tool_limited_servers
    from kiro_crew.session_capabilities import CapabilityStartupError

    key = "dashboard:chat-9"
    assert _worker_tool_limited_servers(key) == ()  # the allocation lets it through
    limited = {**PIXEL, "excludedTools": ["@jira/delete_issue"]}
    (pixel_worker / "pixel.json").write_text(json.dumps(limited), encoding="utf-8")
    with pytest.raises(CapabilityStartupError) as refused:
        session_mcp_projection(MATE_WORKER_AGENT, session_key=key)
    assert str(refused.value) == "capability_tool_limits_unsupported"
    projection = session_mcp_projection(
        MATE_WORKER_AGENT, session_key=key, worker_tool_limits_honoured=True
    )
    assert "jira" in {e.get("name") for e in projection.servers}


@pytest.mark.parametrize("key", ["side:chat-9:cf7104c5701e", "thread:chat-9:m-32ff8968dfae"])
def test_codex_never_gives_a_side_or_thread_turn_its_parents_bot(pixel_worker, key):
    """A codex side or thread turn runs ``REJECT_ALL`` on the stock worker agent, and
    codex runs a third-party server's ``readOnlyHint`` tools without asking. So that
    launch never reads the parent chat's Bot: the turn is refused, and ``jira`` is
    never mounted, even when its client says the session is a Side Chat."""
    from kiro_crew.providers.mirrors.codex import CodexMirror, codex_projection

    with pytest.raises(mate_worker.WorkerKitUnreadable):
        codex_projection(MATE_WORKER_AGENT, session_key=key)
    with pytest.raises(mate_worker.WorkerKitUnreadable):
        CodexMirror().session_projection(MATE_WORKER_AGENT, session_key=key, side_read_only=True)


@pytest.mark.parametrize("key", ["side:chat-9:cf7104c5701e", "thread:chat-9:m-32ff8968dfae"])
def test_a_confined_claude_side_turn_reads_its_parents_bot(pixel_worker, key):
    """claude confines a Side Chat session to the read built-ins, so only that launch
    reads the parent chat's Bot; the same key on an unconfined launch is refused."""
    from kiro_crew.acp.session_mcp_crewmate import crewmate_worker_deny_rules
    from kiro_crew.providers.mirrors.claude_code import ClaudeCodeMirror

    def project(**kw):
        return ClaudeCodeMirror().session_projection(
            MATE_WORKER_AGENT, permission_surface_owned=True, session_key=key, **kw
        )

    assert "jira" in (project(side_read_only=True).agent_spec or {}).get("mcpServers", {})
    with pytest.raises(mate_worker.WorkerKitUnreadable):
        project()
    deny = dict(work_dir=None, session_key=key, backend=ACP_BACKEND_CLAUDE)
    assert crewmate_worker_deny_rules(MATE_WORKER_AGENT, side_turn_confined=True, **deny) == []
    with pytest.raises(mate_worker.WorkerKitUnreadable):
        crewmate_worker_deny_rules(MATE_WORKER_AGENT, **deny)


def test_a_claude_side_chat_reads_its_bots_built_in_limits_each_time(pixel_worker):
    """Each side turn reads the parent Bot's built-in limits through the
    projection its session start reads: ``grep`` excluded after the Side Chat opened
    takes ``Grep`` out, and a limit that start would refuse refuses here too."""
    from kiro_crew.acp.harness_tool_names import CLAUDE_READ_ONLY_BUILTINS
    from kiro_crew.agent_sdk.claude_worker_tools import side_session_builtin_tools
    from kiro_crew.session_capabilities import CapabilityStartupError

    key = "side:chat-9:cf7104c5701e"

    def limit(excluded):
        body = {**PIXEL, "excludedTools": excluded}
        (pixel_worker / "pixel.json").write_text(json.dumps(body), encoding="utf-8")

    reads = tuple(CLAUDE_READ_ONLY_BUILTINS)
    assert side_session_builtin_tools(MATE_WORKER_AGENT, key, None) == reads
    limit(["fs_write"])
    assert side_session_builtin_tools(MATE_WORKER_AGENT, key, None) == reads
    limit(["grep"])
    kept = side_session_builtin_tools(MATE_WORKER_AGENT, key, None)
    assert kept == tuple(t for t in reads if t != "Grep")
    limit(["use_aws"])
    with pytest.raises(CapabilityStartupError):
        side_session_builtin_tools(MATE_WORKER_AGENT, key, None)
    assert side_session_builtin_tools("kirocrew", key, None) is None


def test_a_side_turns_spec_hooks_and_skills_still_read_its_parents_bot(pixel_worker):
    """Only the array a launch mounts is held to the confinement. The readers that
    narrow a side turn (its Crew-fired spec hooks, its skill scope) read the parent
    chat's Bot whatever the launch, so a claude Side Chat's gate is not refused."""
    scoped = mate_worker.mate_service_scope_spec(MATE_WORKER_AGENT, "side:chat-9:cf7104c5701e")
    assert scoped is not None and scoped[0] is not None
    assert "jira" in scoped[0]["mcpServers"]

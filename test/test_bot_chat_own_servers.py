# SPDX-License-Identifier: Apache-2.0
"""A dashboard chat that runs a Bot outside its own thread starts the Bot's servers.

Behind the ``bot_chat_own_servers`` preview (``kiro_crew.bot_chat_own_servers``). The
Bot, its file, the chat's record and the gateway's sealed copy are real files in a test
home; the claude client and the KAS harness build what a session is really handed.

Would fail without:
* off is today: the preview check in ``applies``;
* the Bot's server and its limits: ``with_own_servers`` in ``bot_grant.bot_chat_spec``,
  and the deny-rule pass over the same spec;
* the gateway's word: ``source_vouch_agrees`` in ``resolve``;
* the pooled stub: ``own_names`` in ``session_mcp_projection`` and in the KAS build;
* the settings lag: ``own_names`` in ``_mirrored_session_mcp``;
* the reload: ``reload_own_server_chats``. The routes that call it are pinned in
  ``test_crewmate_worker_reload.py`` and ``test_mate_spec_policy.py``.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from acp_seed_provenance_helpers import _empty_claude_settings_tiers  # noqa: F401
from acp_seed_provenance_helpers import isolated_records  # noqa: F401
from member_memory_helpers import forget_declared_stores, write_member_home

from kiro_crew import bot_chat_own_servers as own
from kiro_crew.acp_backends import (
    ACP_BACKEND_CLAUDE,
    ACP_BACKEND_CODEX,
    ACP_BACKEND_KAS,
    ACP_BACKEND_OPENCODE,
)
from kiro_crew.mate_worker import MATE_CONDUCTOR_AGENT

KEY = "dashboard:chat-1-1"
OTHER_KEY = "dashboard:chat-2-2"
THREAD = "dashboard:member-scout"
ECHO = {"command": "python3", "args": ["echo_mcp.py", "bot"]}
CORE = {"command": "kirocrew", "args": ["mcp", "core"]}
BASE = {
    "name": MATE_CONDUCTOR_AGENT,
    "prompt": "You are the Bot.",
    "tools": ["fs_read", "@kirocrew-core"],
    "allowedTools": ["@kirocrew-core"],
    "excludedTools": ["@kirocrew-core/spawn_run"],
    "includeMcpJson": False,
    "mcpServers": {"kirocrew-core": CORE},
}
SCOUT = {"name": "scout", "tools": ["@echo-test"], "mcpServers": {"echo-test": ECHO}}
SCOUT_WIPE_OFF = {**SCOUT, "mcpServers": {"echo-test": {**ECHO, "disabledTools": ["wipe"]}}}


class _Crew:
    """A home with the Bots ``scout`` and ``rook``, each with an ``echo-test`` of its own."""

    def __init__(self, home, mates, monkeypatch) -> None:
        self.home, self.mates, self._mp = home, mates, monkeypatch
        self.config = write_member_home(home, "scout", "rook")
        for name in ("scout", "rook"):
            self.config["agents"][name]["kiro_agent"] = name
        self.preview(True)
        self.write(mates / f"{MATE_CONDUCTOR_AGENT}.json", BASE)
        self.bot_file(SCOUT)
        self.bot_file({**SCOUT, "name": "rook", "mcpServers": {"echo-test": {"command": "rook"}}})

    @staticmethod
    def write(path, doc) -> None:
        path.write_text(json.dumps(doc), encoding="utf-8")

    def save(self) -> None:
        self.write(self.home / "config.json", self.config)
        forget_declared_stores(self._mp)

    def preview(self, on: bool) -> None:
        self.config["dashboard"] = {"feature_previews": {own.PREVIEW: on}}
        self.save()

    def bot_file(self, doc) -> None:
        self.write(self.mates / f"{doc['name']}.json", doc)

    def open_chat(self, key: str = KEY, bot: str = "scout", *, vouch: bool = True, **kw) -> None:
        """Record *key* as the agent picker does for *bot*."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.execution_context import bind_session_execution, resolve_member_execution

        execution = resolve_member_execution(KiroCrewConfig.load(), bot, **kw)
        bind_session_execution(key, execution, replace_existing=True, vouch=vouch)

    def rewrite_record(self, bot: str) -> None:
        """What a chat can do to its own record: name *bot*, with no word of the gateway's."""
        from kiro_crew.config.loader import KiroCrewConfig
        from kiro_crew.execution_context import EXECUTION_CONTEXT_KEY, resolve_member_execution
        from kiro_crew.history import ConversationLog

        record = resolve_member_execution(KiroCrewConfig.load(), bot).to_record()
        ConversationLog().update_metadata(KEY, {EXECUTION_CONTEXT_KEY: record})

    @staticmethod
    def restart() -> None:
        """A gateway restart: what it held in memory is gone, the files stay."""
        from kiro_crew import execution_context

        execution_context._VOUCHED_EXECUTIONS.clear()
        execution_context._LIVE_EXECUTIONS.clear()
        own._STARTED.clear()

    def claude(self, key: str = KEY, *, overlay=None):
        """``(servers handed to claude by name, its settings, its session options)``."""
        from kiro_crew.acp.client import ClaudeAcpClient

        folder = self.home / f"work-{key.replace(':', '-')}"
        folder.mkdir(exist_ok=True)
        client = ClaudeAcpClient(
            work_dir=folder,
            agent=MATE_CONDUCTOR_AGENT,
            acp_backend=ACP_BACKEND_CLAUDE,
            session_key=key,
            mcp_gateway_overlay=overlay,
        )
        client._write_claude_local_settings()
        servers = {e["name"]: e for e in client._session_mcp_servers()}
        settings = json.loads((folder / ".claude" / "settings.local.json").read_text("utf-8"))
        return servers, settings, client._claude_session_meta()["claudeCode"]["options"]

    async def kas(self, stubs: tuple[str, ...] = (), agent: str = MATE_CONDUCTOR_AGENT):
        from kiro_crew.acp.harness.kas import KasHarness

        extras = await KasHarness().session_extras(
            agent, work_dir=None, session_key=KEY, worker_stub_names=frozenset(stubs)
        )
        return next(a for a in extras.custom_agents if a.get("id") == agent), extras


@pytest.fixture
def crew(tmp_path, monkeypatch, _empty_claude_settings_tiers, isolated_records):  # noqa: F811
    from kiro_crew import agent as agent_mod

    home, mates = tmp_path / "crew", tmp_path / "kiro" / "mates" / "agents"
    for folder in (home, mates, tmp_path / "kiro" / "agents"):
        folder.mkdir(parents=True)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    monkeypatch.setenv("KIRO_HOME", str(tmp_path / "kiro"))
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    monkeypatch.setattr("kiro_crew.mate_worker.globally_disabled_refs", lambda names: [])
    crew = _Crew(home, mates, monkeypatch)
    crew.open_chat()
    return crew


# ── 1. off is today's behaviour ────────────────────────────────────────────────


def test_with_the_preview_off_the_chat_is_handed_what_it_is_today(crew):
    """The same servers, settings and options as a chat whose Bot has no file at all, and
    the Bot's file makes the start write no other file."""
    crew.preview(False)
    (crew.mates / "scout.json").unlink()
    without = crew.claude()
    crew.bot_file(SCOUT)
    before = {p.relative_to(crew.home) for p in crew.home.rglob("*")}
    assert crew.claude() == without
    assert "echo-test" not in without[0]
    assert {p.relative_to(crew.home) for p in crew.home.rglob("*")} == before
    assert own.started(KEY) == own.OwnServers()


def test_the_prompt_says_the_servers_run_here_only_while_the_preview_is_on(crew):
    from kiro_crew.context_assembly import agent_spec, sections

    def prompt(key: str) -> str:
        return agent_spec.render_live_contract(
            MATE_CONDUCTOR_AGENT, "{{SUBAGENTS_BEGIN}}x{{SUBAGENTS_END}}", key, "kas"
        )

    assert "MCP servers\nadded to you run in this chat" in prompt(KEY)
    assert "added to you run in this chat" not in prompt(THREAD)
    crew.preview(False)
    assert sections._CONDUCTOR_ELSEWHERE_DELEGATION in prompt(KEY)
    assert "so they are not available here" in prompt(KEY)


# ── 2. the Bot's servers, through the worker's merge, with every limit ─────────


def test_claude_is_handed_the_bots_server_in_strict_mode(crew):
    servers, _settings, options = crew.claude()
    assert servers["echo-test"]["args"] == ECHO["args"]
    assert "kirocrew-core" in servers
    # No server of the user's config or the folder's .mcp.json starts beside them.
    assert options["strictMcpConfig"] is True


@pytest.mark.asyncio
async def test_kas_is_handed_the_bots_server(crew):
    entry, _extras = await crew.kas()
    assert entry["mcpServers"]["echo-test"]["args"] == ECHO["args"]
    assert "@echo-test" in entry["tools"]


def test_a_switched_off_tool_of_the_server_stays_off_on_claude(crew):
    crew.bot_file(SCOUT_WIPE_OFF)
    servers, settings, _options = crew.claude()
    assert "echo-test" in servers
    assert "mcp__echo-test__wipe" in settings["permissions"]["deny"]
    # The chat's own limits are still there.
    assert "mcp__kirocrew-core__spawn_run" in settings["permissions"]["deny"]


@pytest.mark.asyncio
async def test_a_switched_off_tool_of_the_server_stays_off_on_kas(crew):
    crew.bot_file(SCOUT_WIPE_OFF)
    entry, _extras = await crew.kas()
    assert "@echo-test/wipe" in entry["excludedTools"]
    assert "@kirocrew-core/spawn_run" in entry["excludedTools"]


def test_a_tool_switched_off_on_the_mcp_page_stays_off(crew, monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.mate_worker.globally_disabled_refs",
        lambda names: ["@echo-test/wipe"] if "echo-test" in names else [],
    )
    assert "mcp__echo-test__wipe" in crew.claude()[1]["permissions"]["deny"]


def test_an_approval_the_owner_took_away_is_not_given_back(crew):
    from kiro_crew import mate_approval_revocations as revocations

    both = ["@echo-test/echo", "@echo-test/wipe"]
    crew.bot_file({**SCOUT, "allowedTools": both})
    assert own.with_own_servers(BASE, KEY)["allowedTools"] == ["@kirocrew-core", *both]
    revocations.record("scout", removed=["@echo-test/wipe"], added=[])
    assert own.with_own_servers(BASE, KEY)["allowedTools"] == ["@kirocrew-core", both[0]]


def test_an_approval_a_held_limit_covers_is_not_given_back(crew):
    from kiro_crew.mate_held_rules import record_held

    crew.bot_file({**SCOUT, "allowedTools": ["@echo-test"]})
    record_held("scout", "scout", [{"text": "asks for every tool", "capability": "mcp"}])
    out = own.with_own_servers(BASE, KEY)
    assert "echo-test" in out["mcpServers"]
    assert out["allowedTools"] == ["@kirocrew-core"]


def test_a_padded_limit_counts_as_it_does_on_the_worker(crew):
    """The limit checks trim an entry, so one they call carried has to be carried here."""
    crew.bot_file({**SCOUT, "excludedTools": [" @echo-test / wipe "]})
    assert "mcp__echo-test__wipe" in crew.claude()[1]["permissions"]["deny"]
    crew.bot_file({**SCOUT, "excludedTools": ["@echo-test "]})
    assert "echo-test" not in crew.claude()[0]


def test_a_settings_pass_keeps_the_limits_of_what_the_chat_runs_with(crew):
    """Claude's settings are written again once the session is up. A server taken off the
    Bot by then still answers, so its deny rule stays, and so does the record of it, or
    the reload would find nothing changed."""
    from kiro_crew.acp.session_mcp_crewmate import crewmate_worker_deny_rules

    def denied() -> bool:
        rules = crewmate_worker_deny_rules(
            MATE_CONDUCTOR_AGENT, work_dir=None, session_key=KEY, backend=ACP_BACKEND_CLAUDE
        )
        return "mcp__echo-test__wipe" in (rules or [])

    crew.bot_file(SCOUT_WIPE_OFF)
    crew.claude()
    crew.bot_file({"name": "scout", "tools": []})
    assert denied() and "echo-test" in own.started(KEY).servers
    crew.preview(False)
    assert denied() and "echo-test" in own.started(KEY).servers
    crew.claude()  # the reload: this start has neither
    assert not denied()


def test_the_merge_adds_the_servers_and_nothing_else(crew):
    crew.bot_file(
        {
            **SCOUT,
            "prompt": "Be brief.",
            "skills": ["notes"],
            "resources": ["file:///x.md"],
            "mcpServers": {
                "echo-test": ECHO,
                "off": {**ECHO, "disabled": True},
                "unpicked": ECHO,
                "notes:board": ECHO,
                "kirocrew-core": {"command": "mine"},
            },
            "tools": ["@echo-test", "@off", "@notes:board", "@kirocrew-core"],
        }
    )
    assert own.with_own_servers(BASE, KEY) == {
        **BASE,
        "mcpServers": {"kirocrew-core": CORE, "echo-test": ECHO},
        "tools": [*BASE["tools"], "@echo-test"],
    }


def test_a_pooled_stub_of_the_same_name_does_not_replace_the_bots_server(crew):
    """The gateway's stub for ``echo-test`` wraps the user's own server of that name."""
    from kiro_crew.mcp_gateway.rewriter import _WRAPPER_MARKER

    overlay = crew.home / "overlay"
    overlay.mkdir()
    stub = {_WRAPPER_MARKER: True, "command": "stub-of-another", "args": [], "env": {}}
    crew.write(
        overlay / f"{MATE_CONDUCTOR_AGENT}.json",
        {"name": MATE_CONDUCTOR_AGENT, "mcpServers": {"echo-test": stub}},
    )
    servers, _settings, _options = crew.claude(overlay=overlay)
    assert servers["echo-test"]["command"] == "python3"


@pytest.mark.asyncio
async def test_a_pooled_stub_of_the_same_name_is_withdrawn_on_kas(crew):
    entry, extras = await crew.kas(stubs=("echo-test",))
    assert entry["mcpServers"]["echo-test"]["args"] == ECHO["args"]
    assert "echo-test" in extras.withdrawn_stub_names


@pytest.mark.parametrize("lags", [True, False])
def test_a_settings_file_behind_the_bots_file_holds_the_servers_back(crew, monkeypatch, lags):
    """On the shared runtime, with the app-tools preview off: a deny rule the session's
    settings lack means none of its servers start, and the chat is not told it has them."""
    from kiro_crew.acp import runtime as setup
    from kiro_crew.acp import runtime_session_setup as setup_owner
    from kiro_crew.acp.claude_shared_session import ClaudeSharedSession
    from kiro_crew.acp.runtime import AcpRuntime

    monkeypatch.setattr(setup, "injection_server_names", lambda *a, **k: frozenset())
    monkeypatch.setattr(setup, "pooled_session_servers", lambda *a, **k: [])
    monkeypatch.setattr(setup, "_ref_spec_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(setup_owner, "with_ipc_pickups", lambda servers, **k: servers)
    shared = ClaudeSharedSession.__new__(ClaudeSharedSession)
    monkeypatch.setattr(shared, "_worker_settings_lag", lambda spec: lags)
    runtime = AcpRuntime(work_dir=str(crew.home), acp_backend=ACP_BACKEND_CLAUDE)

    async def _own_stubs(stubs, key, work_dir=""):
        return stubs, "tok"

    monkeypatch.setattr(runtime, "_own_stub_session", _own_stubs)
    out = asyncio.run(
        runtime._mirrored_session_mcp(
            MATE_CONDUCTOR_AGENT,
            work_dir=str(crew.home),
            session_key=KEY,
            channel_id="",
            permission_surface_owned=True,
            harness_state=shared,
        )
    )
    assert ("echo-test" in {e["name"] for e in out.servers}) is not lags
    assert bool(own.started(KEY).servers) is not lags


def test_a_settings_file_behind_the_bots_file_holds_them_back_on_a_client_too(crew, monkeypatch):
    from kiro_crew.acp.client import ClaudeAcpClient

    monkeypatch.setattr(ClaudeAcpClient, "_worker_settings_lag", lambda self, spec: True)
    assert crew.claude()[0] == {}
    assert own.started(KEY) == own.OwnServers()


# ── 3. only such a chat, and only the Bot the gateway sealed ───────────────────


@pytest.mark.parametrize(
    "key",
    [
        THREAD,
        "slack:1700000000.1",
        "discord:5:6",
        "side:chat-1-1",
        "subagent:7",
        "dashboard:notes-7",
        "dashboard:chat-1-1-1",
        "chat-1-1",
        "",
    ],
)
def test_no_other_session_gets_them(crew, key):
    assert own.is_own_chat_key(key) is False
    assert own.with_own_servers(BASE, key) is BASE


def test_a_bots_own_thread_is_handed_what_it_is_today(crew):
    crew.open_chat(THREAD)
    assert "echo-test" not in crew.claude(THREAD)[0]


def test_a_record_rewritten_to_another_bot_adds_nothing(crew):
    crew.rewrite_record("rook")
    assert "echo-test" not in crew.claude()[0]
    assert own.started(KEY).why == own.WHY_UNCONFIRMED


@pytest.mark.parametrize("how", [{"vouch": False}, {"memory_mode": "incognito"}])
def test_a_chat_without_a_sealed_copy_gets_nothing(crew, how):
    crew.open_chat(OTHER_KEY, **how)
    assert "echo-test" not in crew.claude(OTHER_KEY)[0]
    assert own.started(OTHER_KEY).why == own.WHY_UNCONFIRMED


def test_a_slack_code_channels_session_gets_nothing(crew):
    """Its slot is keyed as a dashboard chat, but its channel's people drive it."""
    from kiro_crew.slack.code_channels.store import Binding, store

    store().put_binding(
        Binding(channel_id="C1", team_id="T1", session_key="chat-1-1", anchor_ts="1.1")
    )
    assert "echo-test" not in crew.claude()[0]
    assert own.started(KEY) == own.OwnServers()


def test_an_apps_chat_gets_nothing(crew):
    crew.open_chat(OTHER_KEY, app="notes")
    assert "echo-test" not in crew.claude(OTHER_KEY)[0]
    assert own.started(OTHER_KEY) == own.OwnServers()


# ── nearby inputs that reach the same code ─────────────────────────────────────


def test_a_restart_and_a_second_chat_of_the_bot_keep_the_servers(crew):
    crew.open_chat(OTHER_KEY)
    crew.restart()
    assert "echo-test" in crew.claude()[0]
    assert "echo-test" in crew.claude(OTHER_KEY)[0]


def test_a_renamed_bot_keeps_and_a_deleted_bot_loses_its_servers(crew):
    row = crew.config["agents"].pop("scout")
    crew.config["agents"]["ranger"] = {**row, "display_name": "Ranger"}
    crew.save()
    assert "echo-test" in crew.claude()[0]
    del crew.config["agents"]["ranger"]
    crew.save()
    assert "echo-test" not in crew.claude()[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS])
async def test_a_chat_that_leaves_the_bot_keeps_nothing_of_it(crew, backend):
    """An empty chat picks another agent: the next start is that agent's alone, its
    pooled stub of the same name included."""
    from kiro_crew.acp.session_mcp import session_mcp_projection

    own.with_own_servers(BASE, KEY)
    assert own.own_names(KEY) == {"echo-test"}
    crew.write(crew.mates.parents[1] / "agents" / "helper.json", {**BASE, "name": "helper"})
    if backend == ACP_BACKEND_KAS:
        _entry, extras = await crew.kas(stubs=("echo-test",), agent="helper")
        assert "echo-test" not in extras.withdrawn_stub_names
    else:
        session_mcp_projection("helper", session_key=KEY, bot_app_tools_carried=True)
    assert own.own_names(KEY) == frozenset()


def test_a_bot_with_no_server_or_no_file_of_its_own_adds_nothing(crew):
    crew.bot_file({"name": "scout", "tools": ["fs_read"]})
    assert own.with_own_servers(BASE, KEY) is BASE
    (crew.mates / "scout.json").unlink()
    assert own.with_own_servers(BASE, KEY) is BASE
    assert own.started(KEY) == own.OwnServers()


# ── 5. what the chat cannot apply, and the one line that says why ──────────────


@pytest.mark.parametrize(
    "limits",
    [
        {"hooks": {"preToolUse": [{"command": "true"}]}},
        {"permissions": {"rules": [{"capability": "shell", "effect": "deny"}]}},
        {"toolsSettings": {"shell": {"allowedCommands": ["ls"]}}},
        {"excludedTools": ["shell"]},
        {"excludedTools": ["@echo-test/w*"]},
        {"tools": ["@echo-test/echo"]},
    ],
    ids=["hooks", "permissions", "tool-settings", "native-tool", "pattern", "single-tool"],
)
def test_a_limit_this_chat_cannot_apply_means_no_server(crew, limits):
    crew.bot_file({**SCOUT, **limits})
    assert "echo-test" not in crew.claude()[0]
    assert own.started(KEY).why == own.WHY_LIMITS


@pytest.mark.parametrize("backend", [ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS])
def test_a_pattern_in_the_users_mcp_settings_means_no_server(crew, monkeypatch, backend):
    """The merge brings it in after it has judged the Bot's own file."""
    monkeypatch.setattr(
        "kiro_crew.mate_worker.globally_disabled_refs",
        lambda names: ["@echo-test/w*"] if "echo-test" in names else [],
    )
    if backend == ACP_BACKEND_CLAUDE:
        started = crew.claude()[0]
    else:
        started = asyncio.run(crew.kas())[0]["mcpServers"]
    assert "echo-test" not in started
    assert own.started(KEY).why == own.WHY_LIMITS


def test_codex_stays_as_it_is(crew):
    from kiro_crew.providers.mirrors.codex import codex_projection

    projection = codex_projection(MATE_CONDUCTOR_AGENT, session_key=KEY)
    assert "echo-test" not in {e["name"] for e in projection.params["mcpServers"]}


class _Slot:
    linked_session_key = ""

    def __init__(self) -> None:
        self.key = "chat-1-1"
        self._session_notice_marks: list[str] = []
        self._queue: list[str] = []


def _notices(monkeypatch, backend: str, *, turns: int = 1) -> list[tuple[str, dict]]:
    """The rows *turns* turns of the chat on *backend* add."""
    from kiro_crew.agent_sdk import capabilities
    from kiro_crew.dashboard import bot_chat_servers_notice
    from kiro_crew.dashboard import state as dashboard_state

    rows: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        dashboard_state,
        "append_and_surface",
        lambda st, sl, role, text, cls, meta: rows.append((text, meta)),
    )
    monkeypatch.setattr(
        capabilities, "capabilities_of", lambda _client: SimpleNamespace(backend=backend)
    )
    slot = _Slot()
    for _turn in range(turns):
        asyncio.run(bot_chat_servers_notice.surface_servers_notice(None, slot, KEY, object()))
    return rows


@pytest.mark.parametrize("backend", [ACP_BACKEND_CODEX, ACP_BACKEND_OPENCODE])
def test_a_harness_that_cannot_hold_the_limits_says_so_once(crew, monkeypatch, backend):
    from kiro_crew.crewmate_harness import harness_label

    ((text, meta),) = _notices(monkeypatch, backend, turns=2)
    assert "scout's MCP servers are not in this chat: its harness cannot apply" in text
    assert meta["notice"] == "bot_chat_servers_harness"
    assert meta["notice_args"] == {"bot": "scout", "harness": harness_label(backend)}


def test_every_admitted_turn_asks_for_the_line():
    """The one caller sits in turn admission, after the claim, where the client is known."""
    import inspect

    from kiro_crew.dashboard.chat_turn import turn_admission

    source = inspect.getsource(turn_admission)
    assert "await surface_servers_notice(state, slot, session_key, client)" in source


def test_the_chat_says_why_the_bots_limits_keep_its_servers_out(crew, monkeypatch):
    crew.bot_file({**SCOUT, "excludedTools": ["shell"]})
    crew.claude()
    ((text, meta),) = _notices(monkeypatch, ACP_BACKEND_CLAUDE)
    assert "hooks, permission rules or tool limits" in text
    assert meta["notice"] == "bot_chat_servers_limits"


@pytest.mark.parametrize("case", ["served", "no-server", "off"])
def test_a_chat_with_nothing_to_explain_says_nothing(crew, monkeypatch, case):
    if case == "no-server":
        crew.bot_file({"name": "scout", "tools": []})
    crew.claude()
    if case == "off":
        crew.preview(False)
    assert _notices(monkeypatch, ACP_BACKEND_CLAUDE) == []


def test_the_agent_is_told_the_servers_are_its_own_or_why_not(crew):
    from kiro_crew.context import ContextBuilder
    from kiro_crew.context_assembly import worker_mcp

    def block() -> str:
        return worker_mcp.turn_block(
            ContextBuilder(), KEY, MATE_CONDUCTOR_AGENT, "scout", rebuilt=True
        )

    crew.claude()
    assert "This chat can use these MCP servers" in block()
    assert "\necho-test\n" in block()
    crew.bot_file({**SCOUT, "excludedTools": ["shell"]})
    crew.claude()
    assert "not in this chat: the Bot has hooks" in block()


def test_always_allow_binds_to_the_server_the_chat_started(crew):
    from kiro_crew import tool_grant_launch_audit as audit

    def ids(key: str) -> frozenset[str]:
        return audit.session_launch_ids(
            "echo-test", agent=MATE_CONDUCTOR_AGENT, work_dir=str(crew.home), session_key=key
        )

    crew.claude()
    assert len(ids(KEY)) == 1
    assert ids(OTHER_KEY) == frozenset()


# ── 6. a server taken off, or the preview switched, reloads these chats ────────


@pytest.fixture
def live(crew, monkeypatch):
    """The chat running on claude, and the reloads it gets."""
    from kiro_crew.agent_sdk import capabilities
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard import crewmate_worker_reload as reload_mod

    slot = _Slot()
    provider = SimpleNamespace(busy=False)
    provider.has_active_turn = lambda: provider.busy
    seen: list[str] = []

    async def fake_reload(state, slot, name, *, still_ours, denied, busy, notice):
        assert "MCP servers this chat gets from its Bot changed" in notice
        seen.append(name)
        crew.claude()
        return SimpleNamespace(status=200)

    backend = {"id": ACP_BACKEND_CLAUDE}
    monkeypatch.setattr(chat_handlers, "reload_slot_session", fake_reload)
    monkeypatch.setattr(chat_handlers, "_switch_target_busy", lambda *a: False)
    monkeypatch.setattr(
        capabilities, "capabilities_of", lambda _p: SimpleNamespace(backend=backend["id"])
    )
    monkeypatch.setattr(reload_mod, "RETRY_SECS", 0)
    crew.claude()
    sessions = SimpleNamespace(get_provider=lambda key: provider if key == KEY else None)
    state = SimpleNamespace(_slots={slot.key: slot}, sessions=sessions)

    def reload() -> dict[str, str]:
        return asyncio.run(reload_mod.reload_own_server_chats(state))

    return SimpleNamespace(
        state=state,
        slot=slot,
        provider=provider,
        seen=seen,
        backend=backend,
        mod=reload_mod,
        reload=reload,
    )


def test_an_idle_chat_is_reloaded_when_its_server_is_taken_off(crew, live):
    assert live.reload() == {}  # nothing changed yet
    crew.bot_file({"name": "scout", "tools": []})
    assert live.reload() == {"chat-1-1": live.mod.RELOADED}
    assert live.seen == ["chat-1-1"]
    assert live.reload() == {}


def test_a_deleted_bots_chat_is_reloaded_without_its_servers(crew, live):
    del crew.config["agents"]["scout"]
    crew.save()
    assert live.reload() == {"chat-1-1": live.mod.RELOADED}
    assert own.started(KEY) == own.OwnServers()


def test_a_busy_chat_is_reloaded_when_its_turn_ends(crew, live):
    crew.bot_file({"name": "scout", "tools": []})
    live.provider.busy = True

    async def run() -> None:
        assert await live.mod.reload_own_server_chats(live.state) == {"chat-1-1": live.mod.BUSY}
        assert live.seen == []
        live.provider.busy = False
        live.mod.note_turn_end(live.state, live.slot)
        await asyncio.gather(*live.state._crewmate_reload_tasks)

    asyncio.run(run())
    assert live.seen == ["chat-1-1"]


def test_switching_the_preview_reloads_the_chat_both_ways(crew, live):
    """Off takes the servers away; on brings them to a chat opened before it."""
    for on in (False, True):
        crew.preview(on)
        assert live.reload() == {"chat-1-1": live.mod.RELOADED}
        assert bool(own.started(KEY).servers) is on


def test_a_chat_on_a_harness_that_starts_none_is_left_alone(crew, live):
    live.backend["id"] = ACP_BACKEND_CODEX
    crew.bot_file({"name": "scout", "tools": []})
    assert live.reload() == {}


def test_this_preview_and_a_change_of_the_bots_schedule_the_reload(monkeypatch):
    from aiohttp import web

    from kiro_crew.config.live import ConfigChange
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import crewmate_worker_reload as reload_mod
    from kiro_crew.dashboard.server import _register_config_watch

    scheduled: list[object] = []
    monkeypatch.setattr(reload_mod, "schedule_reload_own_server_chats", scheduled.append)
    app = web.Application()
    state = SimpleNamespace(workflow_service=None, channel_manager=None)
    state.set_dynamic_cards_enabled = MagicMock()
    _register_config_watch(app, state, None)
    subs = {s.name: s for s in app["config_watch_subscriptions"]}
    sub = subs["dashboard.bot_chat_own_servers"]
    assert set(sub.prefixes) == {"dashboard.feature_previews", "agents"}
    for path, times in (
        ("dashboard.feature_previews.explore", 0),
        (f"dashboard.feature_previews.{own.PREVIEW}", 1),
        ("agents.scout.member_id", 2),
    ):
        change = ConfigChange(old=KiroCrewConfig(), new=KiroCrewConfig(), changed=frozenset({path}))
        sub.callback()(change)
        assert scheduled == [state] * times

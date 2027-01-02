"""A chat that starts before the MCP servers answered gets the tools its owner granted.

The tool lists Crew holds are in memory: a gateway start empties them until each server has
answered, and the start's own round lets a person's first word go first. What a chat reads
of them as it starts holds for its life, so with the fabric on two of those reads go on to
the list each server's last probe gave: the grants Crew's gate answers for a hook, and the
tools the engine keeps loaded. The agent's file tools can write that list, so no name in it
narrows what a hook holds or grants what the owner did not. A start with a hook or a deny rule
that holds back less once the servers answered waits for them, and so does one with a harness
that mounts a server by its last check.
"""

from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from kas_agents_helpers import _spec
from test_kas_hook_reach import _answered, _hooked, _judge, _mcp_request
from test_kas_user_hook_files import _point_hooks_dir, _write_user_hook

from kiro_crew import agent_discovery
from kiro_crew import hooks as hooks_mod
from kiro_crew import mcp_discovery_probe_state, mcp_discovery_sse, mcp_tool_names_store
from kiro_crew.acp import kas_hook_mcp, kas_permissions, kas_secret_storage, runtime_spawn_launch
from kiro_crew.acp.batch_guard import _auto_approved
from kiro_crew.acp.fabric_kas_hook_coverage import a_rule_reads_tool_lists
from kiro_crew.acp.harness._common import MANDATORY_MCPS_ENV
from kiro_crew.acp.kas_agents import to_client_custom_agent
from kiro_crew.acp.kas_hook_coverage import hook_held_grants, withhold_hook_gated_auto_approval
from kiro_crew.acp.mcp_relay_launch import relay_elements
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.backends import ACP_BACKEND_ANTIGRAVITY, ACP_BACKEND_CODEX
from kiro_crew.agent_sdk.tool_search import ToolSearchSettings
from kiro_crew.config import live
from kiro_crew.config.loader import config_path
from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE, ScriptHookStore
from kiro_crew.project_hooks_consent import set_choice

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

TOOLS = {"git": ["status", "commit", "push"], "fetch": ["fetch"], "time": ["now", "zone"]}
_REAL = [f"{server}/{tool}" for server, tools in TOOLS.items() for tool in tools]

#: What the agent could make of the stored lists: the real tools, the same names in another
#: case, names no server has, names that read as a pattern, and a server nobody configured.
_FORGED = {
    "git": ["Push", "STATUS", "invented", "*", "st*", *TOOLS["git"]],
    "fetch": ["Fetch", "*", "fetch"],
    "time": ["NOW", "?one", "now", "zone"],
    "made-up": ["anything"],
}
#: The same lists with each tool in another case and none as its server spells it.
_OTHER_CASE = {server: [tool.title() for tool in tools] for server, tools in TOOLS.items()}

_RULES = (
    {"capability": "mcp", "effect": "allow", "match": ["git/*"]},
    {"capability": "mcp", "effect": "allow", "match": ["fetch/fetch", "time/*"]},
    {"capability": "mcp", "effect": "allow", "match": ["git/st*", "time/now"]},
    {"capability": "mcp", "effect": "ask", "match": ["git/push"]},
    {"capability": "mcp", "effect": "deny", "match": ["time/zone"]},
)
#: Every one to three of those rules: what an owner granted, kept at ask and denied.
POLICIES = [
    {"rules": list(rules)} for n in (1, 2, 3) for rules in itertools.combinations(_RULES, n)
]

every_matcher = pytest.mark.parametrize(
    "matcher",
    # fmt: off
    ["*", "", "@mcp", "@git", "@git/*", "@git/st*", "@git/push", "@GIT/Push", "@time/now",
     "@fetch/fetch", "@nobody", "mcp__git__push", "push", "Edit", "shell", "read",
     "shell|@git/push"],
    # fmt: on
)


class _Names:
    """The tool lists a chat can read as it starts."""

    def __init__(self) -> None:
        #: What each server has answered since this start.
        self.answered: dict[str, list[str]] = {}

    def stored(self, lists: dict[str, list[str]]) -> None:
        """Leave *lists* as what the servers' last probes before this start gave."""
        mcp_tool_names_store.store_path().unlink(missing_ok=True)
        for server, tools in lists.items():
            mcp_tool_names_store.record_tool_names(server, tools)


@pytest.fixture
def names(monkeypatch) -> _Names:
    names = _Names()
    for reader in (kas_permissions, kas_hook_mcp):
        monkeypatch.setattr(reader, "cached_mcp_tool_names", lambda s: names.answered.get(s))
    return names


def _held(policy: dict, matcher: str) -> tuple[dict, list[str]]:
    """*policy* behind a hook on *matcher*, and the grants Crew's gate answers for it."""
    behind = withhold_hook_gated_auto_approval(policy, (matcher,))
    assert behind is not None
    return behind, hook_held_grants(policy, behind)


def _run_without_a_card(policy: dict, matcher: str) -> set[str]:
    """The real tools the engine runs by itself behind the hook, and those the gate answers."""
    behind, answered = _held(policy, matcher)
    return {r for r in _REAL if _auto_approved(behind["rules"], r) or f"@{r}" in answered}


@every_matcher
def test_a_chat_asks_for_no_tool_that_one_begun_later_runs(names, matcher):
    names.answered = dict(TOOLS)
    later = [_run_without_a_card(policy, matcher) for policy in POLICIES]
    names.answered = {}
    names.stored(TOOLS)
    assert [_run_without_a_card(policy, matcher) for policy in POLICIES] == later


@every_matcher
def test_a_stored_name_never_narrows_what_a_hook_holds(names, matcher):
    """KAS compares a tool's case and a hook does not: an ask moved to the other spelling
    of a name would leave the real tool to run past the hook."""
    unlisted = [_held(policy, matcher)[0] for policy in POLICIES]
    for lists in (TOOLS, _FORGED, _OTHER_CASE):
        names.stored(lists)
        assert [_held(policy, matcher)[0] for policy in POLICIES] == unlisted


@every_matcher
def test_an_invented_name_grants_nothing_the_owner_did_not(names, matcher):
    names.stored(TOOLS)
    honest = [_run_without_a_card(policy, matcher) for policy in POLICIES]
    names.stored(_FORGED)
    assert [_run_without_a_card(policy, matcher) for policy in POLICIES] == honest
    for policy in POLICIES:
        answered = _held(policy, matcher)[1]
        assert [r for r in answered if not _auto_approved(policy["rules"], r[1:])] == []


def test_what_a_server_answered_since_the_start_goes_before_its_stored_list(names):
    names.answered = {"git": ["status"]}
    names.stored(TOOLS)
    assert _held(POLICIES[0], "*")[1] == ["@git/status"]
    assert runtime_spawn_launch._known_server_tool_names("git") == ["status"]


def test_a_server_no_probe_heard_from_is_unknown_as_before(names):
    names.stored({"time": TOOLS["time"]})
    assert _held(POLICIES[0], "*")[1] == []
    assert runtime_spawn_launch._known_server_tool_names("git") is None


@pytest.mark.parametrize("hook", ["@docs/search", "*"])
def test_the_gate_answers_a_granted_tool_of_a_server_that_has_not_answered(names, hook):
    names.stored({"docs": ["lookup"]})
    granted = _answered(_hooked(hook, allowedTools=["@docs"]))
    assert _judge(_mcp_request(granted)).action == TOOL_AUTO_APPROVE
    # Nothing has listed this one, so nothing says the grant names it.
    assert _judge(_mcp_request(granted, "added_since")).action == TOOL_ALLOW


def test_an_agents_own_server_stays_loaded_before_it_has_answered(names, monkeypatch):
    """The engine reads what stays loaded once, in the handshake: a tool left out of it is
    missing from the model's list for as long as the engine runs."""
    monkeypatch.delenv(MANDATORY_MCPS_ENV, raising=False)
    monkeypatch.setattr(kas_secret_storage, "persistence_enabled", lambda: False)
    names.stored({"srv": ["one", "two"]})
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._tool_search = ToolSearchSettings(True, 5, 50_000)
    runtime._projected_spawn_spec = lambda: {"tools": ["@srv"]}
    capabilities = asyncio.run(runtime_spawn_launch._handshake_client_capabilities(runtime))
    loaded = capabilities["_meta"]["kiro"]["settings"]["toolSearch"]["neverDefer"]
    assert {"srv::one", "srv::two"} <= set(loaded)


@pytest.mark.parametrize(
    "backend, by_check",
    [(ACP_BACKEND_KAS, False), (ACP_BACKEND_ANTIGRAVITY, True), (ACP_BACKEND_CODEX, True)],
)
def test_some_harnesses_mount_a_server_by_its_last_check_and_kiro_agent_does_not(
    monkeypatch, backend, by_check
):
    """One broken server ends every turn on Antigravity unless a check has found it, and Codex
    reaches no server of the older transport that no check has found."""
    servers = [
        {"name": "git", "command": "/srv/git", "args": [], "env": []},
        {"name": "docs", "url": "https://docs.example/mcp", "headers": []},
    ]
    before = relay_elements(servers, backend=backend)
    failed = SimpleNamespace(status="error")
    monkeypatch.setattr(mcp_discovery_probe_state, "probe_metadata", lambda _name: failed)
    monkeypatch.setattr(mcp_discovery_sse, "speaks_only_sse", lambda _url: True)
    assert (relay_elements(servers, backend=backend) != before) is by_check


class _Hooks:
    """A hook in each place a person writes one."""

    def __init__(self, home: Path, agents: Path) -> None:
        self._home, self._agents = home, agents

    def on_the_hooks_page(self, matcher: str, **fields: object) -> None:
        hook = {"name": "guard", "event": "PreToolUse", "matcher": matcher, "command": "true"}
        store = hooks_mod.get_global_hook_store()
        assert store is not None
        store.create({**hook, **fields})

    def in_a_hook_file(self, matcher: str) -> None:
        _write_user_hook(self._home, "guard.json", [self._document(matcher)])

    def in_an_agent_file(self, matcher: str, event: str = "preToolUse") -> None:
        self.agent(hooks={event: [{"matcher": matcher, "command": "true"}]})

    def in_a_project_folder(self, matcher: str, on: bool = True) -> None:
        set_choice(self.project(matcher), on)

    def project(self, matcher: str) -> Path:
        folder = self._home / "repo"
        (folder / ".kiro" / "hooks").mkdir(parents=True)
        text = json.dumps({"version": "v1", "hooks": [self._document(matcher)]})
        (folder / ".kiro" / "hooks" / "guard.json").write_text(text, encoding="utf-8")
        return folder

    def in_an_agent_file_as_a_document(self, matcher: str) -> None:
        self.agent(hooks=[self._document(matcher)])

    def _document(self, matcher: str) -> dict:
        action = {"type": "command", "command": "true"}
        return {"name": "guard", "trigger": "PreToolUse", "matcher": matcher, "action": action}

    def agent(self, **fields: object) -> None:
        text = json.dumps({"name": "guarded", "prompt": "p", **fields})
        (self._agents / "guarded.json").write_text(text, encoding="utf-8")


@pytest.fixture
def hooks(tmp_path, monkeypatch) -> _Hooks:
    agents = tmp_path / "agents"
    agents.mkdir()
    monkeypatch.setattr(agent_discovery, "_KIRO_AGENTS_DIR", agents)
    # The page's own store, as the dashboard registers it: one a test before this left
    # would be read instead.
    monkeypatch.setattr(hooks_mod, "_global_script_hook_store", ScriptHookStore())
    _point_hooks_dir(monkeypatch, tmp_path)
    return _Hooks(tmp_path, agents)


@every_matcher
def test_a_start_waits_for_the_answers_exactly_where_they_change_what_a_hook_holds(
    names, hooks, matcher
):
    """An ask on a whole server stays for the life of a chat begun before it answered."""
    before = [_held(policy, matcher)[0] for policy in POLICIES]
    names.answered = dict(TOOLS)
    after = [_held(policy, matcher)[0] for policy in POLICIES]
    names.stored(TOOLS)
    hooks.on_the_hooks_page(matcher)
    assert a_rule_reads_tool_lists() is (before != after)


@pytest.mark.parametrize(
    "where",
    [
        "on_the_hooks_page",
        "in_a_hook_file",
        "in_an_agent_file",
        "in_an_agent_file_as_a_document",
        "in_a_project_folder",
    ],
)
def test_a_start_waits_wherever_such_a_hook_is_written(names, hooks, where):
    names.stored(TOOLS)
    assert not a_rule_reads_tool_lists()
    getattr(hooks, where)("@git/push")
    assert a_rule_reads_tool_lists()


def test_a_start_waits_for_a_hook_in_a_bots_folder_that_only_kiro_cli_trusts(
    names, hooks, monkeypatch
):
    """A Slack channel bound to that Bot works in the folder, and no record of Crew names it."""
    folder = hooks.project("@git/push")
    monkeypatch.setattr(live, "snapshot", lambda: None)
    config_path().write_text(json.dumps({"workspaces": {"repo": {"dir": str(folder)}}}), "utf-8")
    names.stored(TOOLS)
    assert not a_rule_reads_tool_lists()
    trusts = "kiro_crew.kiro_cli_workspace_trust.kiro_cli_trusts_folder"
    monkeypatch.setattr(trusts, lambda _folder: True)
    assert a_rule_reads_tool_lists()


def test_a_hook_that_holds_no_call_back_keeps_no_start_waiting(names, hooks):
    names.stored(TOOLS)
    hooks.in_a_project_folder("@git/push", on=False)
    hooks.on_the_hooks_page("@git/push", event="PostToolUse")
    hooks.on_the_hooks_page("@git/commit", enabled=False)
    hooks.in_an_agent_file("@git/push", event="postToolUse")
    assert not a_rule_reads_tool_lists()


@pytest.mark.parametrize("granted", [["@git"], ["*"], ["@git/status", "@time/now"], ["fs_read"]])
@pytest.mark.parametrize(
    "pattern", ["@git/push", "PUSH", "@git/st*", "@time/zone", "@nobody/push", "*rm -rf*"]
)
def test_a_start_waits_for_the_answers_exactly_where_they_change_what_a_deny_rule_leaves(
    names, hooks, monkeypatch, pattern, granted
):
    """Beside such a rule an agent's grant of the whole server becomes one grant for each other
    tool the server has listed: a chat begun before that asks for every one of them."""
    monkeypatch.setattr(live, "snapshot", lambda: None)
    config_path().write_text(json.dumps({"hooks": {"auto_deny_tools": [pattern]}}), "utf-8")
    servers = {server: {"command": "x"} for server in TOOLS}
    spec = _spec(mcpServers=servers, allowedTools=granted)
    before = to_client_custom_agent("a", spec, "p").get("permissions")
    names.answered = dict(TOOLS)
    after = to_client_custom_agent("a", spec, "p").get("permissions")
    names.stored(TOOLS)
    hooks.agent(mcpServers=servers, allowedTools=granted)
    assert a_rule_reads_tool_lists() is (before != after)


def test_a_start_that_cannot_read_the_hooks_waits(names, hooks, monkeypatch):
    def _fails(*_a: object, **_k: object) -> None:
        raise OSError("no such device")

    monkeypatch.setattr(agent_discovery, "parsed_agent_specs", _fails)
    assert a_rule_reads_tool_lists()


@pytest.mark.usefixtures("runtime_fabric_off")
def test_off_the_stored_lists_are_not_read(names, monkeypatch):
    names.stored(TOOLS)
    monkeypatch.setattr(mcp_tool_names_store, "_load", lambda *_a, **_k: pytest.fail("read"))
    assert _held(POLICIES[0], "*")[1] == []
    assert runtime_spawn_launch._known_server_tool_names("git") is None

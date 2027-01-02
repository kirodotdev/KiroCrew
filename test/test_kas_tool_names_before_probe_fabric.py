"""A chat that starts before the MCP servers answered gets the tools its owner granted.

The tool lists Crew holds are in memory: a gateway start empties them until each server has
answered, and the start's own round lets a person's first word go first. What a chat reads
of them as it starts holds for its life, so with the fabric on two of those reads go on to
the list each server's last probe gave: the grants Crew's gate answers for a hook, and the
tools the engine keeps loaded. The agent's file tools can write that list, so no name in it
narrows what a hook holds or grants what the owner did not.
"""

from __future__ import annotations

import asyncio
import itertools

import pytest
from test_kas_hook_reach import _answered, _hooked, _judge, _mcp_request

from kiro_crew import mcp_tool_names_store
from kiro_crew.acp import kas_permissions, kas_secret_storage, runtime_spawn_launch
from kiro_crew.acp.batch_guard import _auto_approved
from kiro_crew.acp.harness._common import MANDATORY_MCPS_ENV
from kiro_crew.acp.kas_hook_coverage import hook_held_grants, withhold_hook_gated_auto_approval
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.agent_sdk.tool_search import ToolSearchSettings
from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE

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
    monkeypatch.setattr(kas_permissions, "cached_mcp_tool_names", lambda s: names.answered.get(s))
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


@pytest.mark.usefixtures("runtime_fabric_off")
def test_off_the_stored_lists_are_not_read(names, monkeypatch):
    names.stored(TOOLS)
    monkeypatch.setattr(mcp_tool_names_store, "_load", lambda *_a, **_k: pytest.fail("read"))
    assert _held(POLICIES[0], "*")[1] == []
    assert runtime_spawn_launch._known_server_tool_names("git") is None

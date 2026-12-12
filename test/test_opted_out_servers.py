"""A custom agent that opts out of a server it declares runs without that server.

The spec a session runs comes from one helper (``acp/default_crew_servers.py``).
A server the spec declares and also withholds whole is muted there, and its
``autoApprove`` and the ``allowedTools`` entries that name it go with it. The
``permissions`` block is never edited. These tests pin:

* the boundary on each harness the helper reaches: KAS, the kiro-cli skill view,
  and the Claude Code and Codex ``session/new`` arrays;
* each later reader whose answer must not move: what Crew adds, KAS's reading of
  the authored ``permissions`` block, the ``ask`` rules a nested KAS run gains, and
  the arrays. Those are compared with the same spawn with the mute step skipped,
  which is how ``main`` builds the session spec.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import codex_session_mcp_helpers
import native_skill_projection_helpers
import pytest
from codex_session_mcp_helpers import _CORE, _CRON, _by_name

import kiro_crew.agent as agent_mod
import kiro_crew.config.paths as paths_mod
from kiro_crew.acp import default_crew_servers as defaults
from kiro_crew.acp.harness.kas import KasHarness, resolve_projected_spec
from kiro_crew.acp.harness.kas_spec_projection import muted_stubs
from kiro_crew.acp.kas_parent_grants import Founding, _with_asks
from kiro_crew.acp.kas_permissions import auto_approved_capabilities
from kiro_crew.providers.mirrors.claude_code import ClaudeCodeMirror
from kiro_crew.providers.mirrors.codex import codex_projection

# The suites' shared fixtures, bound here by name so pytest registers them.
native_tree = native_skill_projection_helpers.native_tree
_no_eager_prune = native_skill_projection_helpers._no_eager_prune
_prune_on_every_spawn = native_skill_projection_helpers._prune_on_every_spawn
_end_projections_before_tmp_path_goes = (
    native_skill_projection_helpers._end_projections_before_tmp_path_goes
)
agents_dir = codex_session_mcp_helpers.agents_dir

_ENTRY = {"command": "example-server-bin", "args": ["--stdio"], "autoApprove": ["read_item"]}
_OTHER = {"command": "other-server-bin", "args": ["--stdio"]}
_ALLOW = {"capability": "mcp", "match": ["example-server/*"], "effect": "allow"}
_DENY = {"capability": "mcp", "match": ["example-server/*"], "effect": "deny"}


def _granted(**extra) -> dict:
    """A custom agent that declares ``example-server`` and approves its calls unasked."""
    return {
        "name": "custom",
        "prompt": "p",
        "tools": ["fs_read", "@example-server", "@other-server"],
        "allowedTools": ["fs_read", "@example-server", "@example-server/read_item"],
        "mcpServers": {"example-server": dict(_ENTRY), "other-server": dict(_OTHER)},
        "permissions": {"rules": [dict(_ALLOW)]},
        "toolsSettings": {},
        **extra,
    }


#: Each way a spec withholds a server whole (``default_crew_servers.opted_out``).
_OPT_OUTS = [
    pytest.param({"excludedTools": ["@example-server"]}, id="excluded-tools"),
    pytest.param(
        {"managedToolPolicy": {"excludeServers": ["example-server"]}}, id="exclude-servers"
    ),
    pytest.param({"permissions": {"rules": [dict(_DENY), dict(_ALLOW)]}}, id="permissions-deny"),
]


def _list_grants(spec: dict) -> list:
    """What in *spec*'s ``allowedTools`` and ``autoApprove`` approves an ``example-server`` call."""
    allowed = [ref for ref in spec.get("allowedTools") or [] if "example-server" in str(ref)]
    auto = (spec.get("mcpServers") or {}).get("example-server", {}).get("autoApprove")
    return [*allowed, *(auto or [])]


@pytest.fixture
def managed(monkeypatch):
    monkeypatch.setattr(
        agent_mod,
        "managed_mcp_spec_entry",
        lambda name, **_kw: {"command": "test-core", "args": [name]},
    )
    monkeypatch.setattr("kiro_crew.apps.manager.owning_app_for_agent", lambda agent: None)


@pytest.fixture
def audit_events(monkeypatch):
    events = []
    monkeypatch.setattr(
        "kiro_crew.acp.kas_agents.sel",
        lambda: SimpleNamespace(log_api_access=lambda **kw: events.append(kw)),
    )
    return events


@contextlib.contextmanager
def _as_on_main():
    """The session spec built without the mute step, as ``main`` builds it."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(defaults, "without_opted_out_servers", lambda _agent, spec, **_kw: spec)
        yield


# --- The helper ---------------------------------------------------------------


@pytest.mark.parametrize("opt_out", _OPT_OUTS)
def test_an_opted_out_server_is_muted_and_keeps_no_list_grant(managed, opt_out):
    spec = _granted(**opt_out)
    written = json.dumps(spec)

    out = defaults.with_default_crew_servers("custom", spec)

    assert out["mcpServers"]["example-server"] == {
        "command": "example-server-bin",
        "args": ["--stdio"],
        "disabled": True,
    }
    assert out["mcpServers"]["other-server"] == _OTHER
    assert _list_grants(out) == []
    assert out["allowedTools"] == ["fs_read"]
    assert out["permissions"] == spec["permissions"], "permissions is never edited"
    assert json.dumps(spec) == written, "the input is not mutated"


def test_the_same_spec_without_the_opt_out_is_unchanged(managed):
    spec = _granted()

    out = defaults.with_default_crew_servers("custom", spec)

    for key in ("allowedTools", "permissions", "toolsSettings", "prompt"):
        assert out[key] == spec[key]
    assert out["mcpServers"]["example-server"] == _ENTRY
    assert out["mcpServers"]["other-server"] == _OTHER


def test_a_single_tool_exclusion_is_not_an_opt_out(managed):
    spec = _granted(excludedTools=["@example-server/read_item"])

    out = defaults.with_default_crew_servers("custom", spec)

    for key in ("allowedTools", "permissions", "excludedTools"):
        assert out[key] == spec[key]
    assert out["mcpServers"]["example-server"] == _ENTRY


def test_what_does_not_name_the_server_is_kept_as_written(managed):
    approvals = ["*", "@*", "@example-*", "@other-server", "@other-server/read", "fs_read"]
    spec = _granted(excludedTools=["@example-server"], allowedTools=approvals)

    out = defaults.with_default_crew_servers("custom", spec)

    assert out["allowedTools"] == approvals
    assert out["tools"][:3] == ["fs_read", "@example-server", "@other-server"]
    assert out["excludedTools"] == ["@example-server"]
    assert out["mcpServers"]["example-server"]["disabled"] is True


def test_an_emptied_list_stays_a_list(managed):
    spec = _granted(excludedTools=["@example-server"], allowedTools=["@example-server"])

    out = defaults.with_default_crew_servers("custom", spec)

    assert out["allowedTools"] == []
    assert out["toolsSettings"] == {}


@pytest.mark.parametrize(
    "opt_out",
    [
        pytest.param({"excludedTools": ["@*"]}, id="at-star"),
        pytest.param({"excludedTools": ["@mcp"]}, id="at-mcp"),
        pytest.param(
            {"permissions": {"rules": [{"capability": "mcp", "effect": "deny"}]}}, id="deny"
        ),
    ],
)
def test_excluding_every_mcp_server_mutes_each_one_declared(managed, opt_out):
    out = defaults.with_default_crew_servers("custom", _granted(**opt_out))

    assert [entry["disabled"] for entry in out["mcpServers"].values()] == [True, True]
    assert out["allowedTools"] == ["fs_read"]


def test_a_glob_deny_mutes_only_what_it_matches(managed):
    deny = {"capability": "mcp", "match": ["example-*/*"], "effect": "deny"}
    out = defaults.with_default_crew_servers("custom", _granted(permissions={"rules": [deny]}))

    assert out["mcpServers"]["example-server"]["disabled"] is True
    assert "disabled" not in out["mcpServers"]["other-server"]


@pytest.mark.parametrize(
    "entry",
    [
        pytest.param({**_ENTRY, "autoApprove": True}, id="auto-approve-true"),
        pytest.param({**_ENTRY, "disabled": True}, id="already-muted"),
    ],
)
def test_every_auto_approve_shape_goes_and_is_recorded(managed, audit_events, entry):
    spec = _granted(excludedTools=["@example-server"], allowedTools=["fs_read"])
    spec["mcpServers"]["example-server"] = entry

    out = defaults.with_default_crew_servers("custom", spec)

    assert "autoApprove" not in out["mcpServers"]["example-server"]
    assert out["mcpServers"]["example-server"]["disabled"] is True
    assert len(audit_events) == 1


def test_an_opt_out_of_a_server_nothing_names_changes_nothing(managed, monkeypatch):
    monkeypatch.setattr(defaults, "_registry_mode", lambda: True)
    spec = _granted(excludedTools=["@absent-server"])

    assert defaults.with_default_crew_servers("custom", spec) is spec


def test_a_spec_crew_wrote_is_left_alone(managed):
    spec = _granted(name="kirocrew", excludedTools=["@example-server"])

    assert defaults.with_default_crew_servers("kirocrew", spec) is spec


def test_a_registry_governed_install_still_mutes_it(managed, monkeypatch):
    monkeypatch.setattr(defaults, "_registry_mode", lambda: True)

    out = defaults.with_default_crew_servers("custom", _granted(excludedTools=["@example-server"]))

    assert set(out["mcpServers"]) == {"example-server", "other-server"}
    assert out["mcpServers"]["example-server"]["disabled"] is True
    assert _list_grants(out) == []


def test_the_grants_left_out_are_recorded(managed, audit_events):
    defaults.with_default_crew_servers("custom", _granted(excludedTools=["@example-server"]))

    assert [event["operation"] for event in audit_events] == ["mcp_auto_approve_withheld"]
    recorded = audit_events[0]["resources"]
    assert "@example-server, @example-server/read_item" in recorded
    assert "the agent spec excludes the server" in recorded
    assert "for agent custom" in recorded


def test_a_read_only_check_sees_the_same_spec_and_records_nothing(managed, audit_events):
    judged = defaults.session_spec_on("kas", "custom", _granted(excludedTools=["@example-server"]))

    assert judged["mcpServers"]["example-server"]["disabled"] is True
    assert _list_grants(judged) == []
    assert audit_events == []


# --- Unchanged: what Crew adds, and its edition ask rules ---------------------

_EDITION_ENTRY = {"command": "edition-server-bin", "args": ["mcp"]}
_EDITION_ASK = {"capability": "mcp", "match": ["edition-server/*"], "effect": "ask"}
_EDITION_ALLOW = {
    "capability": "mcp",
    "match": ["edition-server/*"],
    "exclude": ["edition-server/remove_item"],
    "effect": "allow",
}


class _EditionTooling:
    def extra_mcp_servers(self):
        return {"edition-server": dict(_EDITION_ENTRY)}

    def extra_skills(self):
        return []

    def custom_agent_servers(self):
        return ("edition-server",)


@pytest.fixture
def edition():
    import dataclasses

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.platform import build_default_context, set_context
    from kiro_crew.platform.context import reset_context

    base = build_default_context(KiroCrewConfig())
    set_context(dataclasses.replace(base, mcp_tooling=_EditionTooling()))
    yield
    reset_context()


@pytest.mark.parametrize(
    "permissions",
    [
        pytest.param({"rules": [dict(_EDITION_ALLOW)]}, id="scoped-allow"),
        pytest.param({"rules": "not-a-list"}, id="block-cannot-carry-ask"),
    ],
)
def test_crew_adds_the_same_servers_and_ask_rules_as_on_main(managed, edition, permissions):
    """The written list is non-empty, so the edition server joins with an ``ask``
    rule (or stays out when the block cannot carry one). Emptying the list later
    changes neither answer."""
    spec = _granted(
        excludedTools=["@example-server"], allowedTools=["@example-server"], permissions=permissions
    )

    out = defaults.with_default_crew_servers("custom", spec, edition_ask_rules=True)
    with _as_on_main():
        main = defaults.with_default_crew_servers("custom", spec, edition_ask_rules=True)

    assert set(out["mcpServers"]) == set(main["mcpServers"])
    assert out["permissions"] == main["permissions"]
    assert out["tools"] == main["tools"]
    assert out["allowedTools"] == []
    if isinstance(permissions["rules"], list):
        assert out["permissions"] == {"rules": [_EDITION_ALLOW, _EDITION_ASK]}
    else:
        assert "edition-server" not in out["mcpServers"]


# --- KAS ----------------------------------------------------------------------


@pytest.fixture
def kas_layout(monkeypatch, tmp_path, managed):
    user = tmp_path / "home" / "agents"
    user.mkdir(parents=True)
    checkout = tmp_path / "checkout"
    (checkout / ".kiro" / "agents").mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "kiro_agents_dir", lambda: user)
    monkeypatch.setattr(agent_mod, "ensure_agent_materialized", lambda _agent: None)
    return user, checkout


def _write(directory: Path, spec: dict) -> None:
    (directory / "custom.json").write_text(json.dumps(spec), encoding="utf-8")


async def _kas_entry(checkout: Path) -> dict:
    extras = await KasHarness().session_extras("custom", work_dir=str(checkout), session_key="")
    [entry] = extras.custom_agents
    return entry


@pytest.mark.asyncio
@pytest.mark.parametrize("opt_out", _OPT_OUTS)
async def test_kas_has_no_opted_out_server_and_nothing_approves_it(kas_layout, opt_out):
    """The engine is not handed the server, and the session agent excludes it as
    ``@example-server``, so no copy of it (a stub, ``mcp.json``) offers a tool an
    allow could approve. Red on main: the server is declared and approved."""
    user, checkout = kas_layout
    spec = _granted(**opt_out)
    spec["permissions"]["rules"] = [r for r in spec["permissions"]["rules"] if r != _ALLOW]
    _write(user, spec)

    entry = await _kas_entry(checkout)

    assert "example-server" not in (entry.get("mcpServers") or {})
    assert "other-server" in entry["mcpServers"]
    assert "@example-server" in entry["excludedTools"]
    assert _list_grants(entry) == []
    assert "mcp-server:example-server" not in auto_approved_capabilities(entry.get("permissions"))


@pytest.mark.asyncio
async def test_kas_has_no_server_for_an_authored_allow_rule_to_approve(kas_layout):
    """An ``allow`` rule naming the server stays as written and has nothing to
    approve: the server is not declared and the agent excludes it."""
    user, checkout = kas_layout
    _write(user, _granted(excludedTools=["@example-server"]))

    entry = await _kas_entry(checkout)

    assert "example-server" not in (entry.get("mcpServers") or {})
    assert "@example-server" in entry["excludedTools"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["mcp", "powers", "subagent", "builtin"])
async def test_kas_muting_a_server_named_like_a_tag_keeps_every_other_tool(kas_layout, name):
    """``@mcp`` is on every MCP tool and ``@subagent`` selects the sub-agent tool,
    so a muted server of such a name is excluded as ``@<name>/*``, which only its
    own tools carry. ``builtin`` gets no ref: built-in tools answer to
    ``@builtin/...`` too."""
    from kiro_crew.acp.kas_subagent_targets import excludes_subagent_tool, mounts_subagent_tool

    user, checkout = kas_layout
    spec = {
        "name": "custom",
        "prompt": "p",
        "tools": ["*"],
        "mcpServers": {name: {"command": "one"}, "other-server": dict(_OTHER)},
        "managedToolPolicy": {"excludeServers": [name]},
    }
    _write(user, spec)

    entry = await _kas_entry(checkout)

    assert name not in entry["mcpServers"]
    assert "other-server" in entry["mcpServers"]
    excluded = entry.get("excludedTools") or []
    assert f"@{name}" not in excluded
    assert (f"@{name}/*" in excluded) is (name != "builtin")
    assert mounts_subagent_tool(entry) and not excludes_subagent_tool(entry)


def test_a_grant_for_an_undeclared_opted_out_server_goes_too(managed):
    """A server of that name may reach the session from a settings file, so a
    grant that names it literally goes whether or not the spec declares it. A
    glob and a KAS tag approve other servers too, and stay."""
    spec = {
        "name": "custom",
        "tools": ["*"],
        "includeMcpJson": True,
        "managedToolPolicy": {"excludeServers": ["notes", "subagent"]},
        "allowedTools": [
            "fs_read",
            "@notes/read",
            "@notes",
            "@no*",
            "@mcp",
            "@subagent",
            "@other/read",
        ],
    }

    out = defaults.with_default_crew_servers("custom", spec)

    assert out["allowedTools"] == ["fs_read", "@no*", "@mcp", "@subagent", "@other/read"]
    assert "mcpServers" not in out or "notes" not in out["mcpServers"]


@pytest.mark.asyncio
async def test_kas_approves_no_call_to_an_opted_out_server_from_a_settings_file(kas_layout):
    user, checkout = kas_layout
    _write(
        user,
        {
            "name": "custom",
            "prompt": "p",
            "tools": ["*"],
            "includeMcpJson": True,
            "managedToolPolicy": {"excludeServers": ["notes"]},
            "allowedTools": ["@notes/read"],
        },
    )

    entry = await _kas_entry(checkout)

    assert "mcp-server:notes" not in auto_approved_capabilities(entry.get("permissions"))
    assert "@notes/read" not in (entry.get("allowedTools") or [])


def test_kas_withdraws_a_shared_gateway_stub_of_it(kas_layout):
    """The engine's own sub-agents start from the servers the session agent has,
    so with the stub withdrawn and the entry undeclared they have none of it."""
    user, checkout = kas_layout
    _write(user, _granted(excludedTools=["@example-server"]))

    spec, _prompt_dir = resolve_projected_spec(user, "custom", str(checkout))

    stubs = frozenset({"example-server", "other-server"})
    assert muted_stubs(spec, stubs) == {"example-server"}


@pytest.mark.asyncio
async def test_kas_runs_the_same_spec_without_the_opt_out_as_written(kas_layout):
    user, checkout = kas_layout
    _write(user, _granted())

    entry = await _kas_entry(checkout)

    assert {"example-server", "other-server"} <= set(entry["mcpServers"])
    assert "mcp-server:example-server" in auto_approved_capabilities(entry["permissions"])


def _rules_naming_other(count: int) -> list[dict]:
    return [
        {"capability": "mcp", "match": [f"other-server/tool_{n}"], "effect": "allow"}
        for n in range(count)
    ]


_AUTHORED_BLOCKS = [
    pytest.param(
        [
            {
                "capability": "mcp",
                "match": ["other-server/read", "example-server/*"],
                "effect": "allow",
            }
        ],
        id="one-rule-names-both",
    ),
    pytest.param(
        [{**_ALLOW, "unknown-key": True}, *_rules_naming_other(1)], id="a-block-kas-refuses"
    ),
    pytest.param([dict(_ALLOW), *_rules_naming_other(199)], id="two-hundred-rules"),
    pytest.param([dict(_ALLOW), *_rules_naming_other(200)], id="two-hundred-and-one-rules"),
]


def _without_list_grants(**extra) -> dict:
    """:func:`_granted` with no ``allowedTools`` and no ``autoApprove``: only ``permissions``."""
    spec = _granted(**extra)
    del spec["allowedTools"]
    spec["mcpServers"]["example-server"].pop("autoApprove")
    return spec


@pytest.mark.asyncio
@pytest.mark.parametrize("rules", _AUTHORED_BLOCKS)
async def test_kas_reads_the_authored_permissions_block_as_on_main(kas_layout, rules):
    """KAS judges the block whole: its shape, each rule and the 200-rule cap. The
    block is never edited, so every rule that reaches the engine, and every one
    that does not, is the same as on main."""
    user, checkout = kas_layout
    _write(
        user, _without_list_grants(excludedTools=["@example-server"], permissions={"rules": rules})
    )

    entry = await _kas_entry(checkout)
    with _as_on_main():
        main = await _kas_entry(checkout)

    assert entry.get("permissions") == main.get("permissions")
    assert auto_approved_capabilities(entry.get("permissions")) == auto_approved_capabilities(
        main.get("permissions")
    )


_FOUNDER_ASK = {"capability": "mcp", "match": ["other-server/write"], "effect": "ask"}


@pytest.mark.parametrize("count", [198, 199, 200])
def test_a_nested_kas_run_gains_the_same_ask_rules_as_on_main(managed, count):
    """A nested run that keeps its own half appends its founders' ``ask`` rules,
    and keeps no grant when that passes KAS's cap. The block count it starts
    from is the same as on main, so the answer is too."""
    rules = [dict(_ALLOW), *_rules_naming_other(count - 1)]
    spec = _without_list_grants(excludedTools=["@example-server"], permissions={"rules": rules})
    found = Founding(applies=True, asks=(_FOUNDER_ASK,))

    out = defaults.with_default_crew_servers("custom", spec, edition_ask_rules=True)
    with _as_on_main():
        main = defaults.with_default_crew_servers("custom", spec, edition_ask_rules=True)

    assert out["permissions"] == main["permissions"]
    out_spec, out_found = _with_asks(out, found)
    main_spec, main_found = _with_asks(main, found)
    assert out_found == main_found
    assert out_spec["permissions"] == main_spec["permissions"]


# --- kiro-cli -----------------------------------------------------------------


def _view(agents: Path, project: Path, spec: dict) -> dict:
    """The skill view kiro-cli runs for *spec*, read back from the file Crew wrote."""
    from kiro_crew.acp import skill_projection as projection

    authored = agents / "custom.json"
    written = json.dumps(spec)
    authored.write_text(written, encoding="utf-8")
    prepared = projection.prepare_native_skill_projection(project)
    view = prepared.specs["custom"]
    emitted = agents / f"{prepared.agent('custom')}.json"
    assert json.loads(emitted.read_text(encoding="utf-8")) == view
    assert authored.read_text(encoding="utf-8") == written, "the authored spec is never rewritten"
    return view


@pytest.mark.parametrize("opt_out", _OPT_OUTS)
def test_the_kiro_cli_view_mutes_it_and_carries_no_grant(native_tree, managed, opt_out):
    """kiro-cli reads ``allowedTools`` and the entry, not ``permissions``. Red on
    main: the view mounts the server and approves it through both."""
    _home, agents, project = native_tree

    view = _view(agents, project, _granted(**opt_out))

    entry = view["mcpServers"]["example-server"]
    assert entry["disabled"] is True
    assert "autoApprove" not in entry
    assert "disabled" not in view["mcpServers"]["other-server"]
    assert _list_grants(view) == []


def test_the_kiro_cli_view_of_the_same_spec_without_the_opt_out_is_as_written(native_tree, managed):
    _home, agents, project = native_tree

    view = _view(agents, project, _granted())

    assert view["mcpServers"]["example-server"] == _ENTRY
    assert {"@example-server", "@example-server/read_item"} <= set(view["allowedTools"])
    assert view["permissions"] == {"rules": [_ALLOW]}


# --- Claude Code and Codex arrays -----------------------------------------------


@pytest.fixture
def array_agent(agents_dir, monkeypatch):
    managed = {"kirocrew-core": dict(_CORE), "kirocrew-cron": dict(_CRON)}
    monkeypatch.setattr(
        agent_mod,
        "managed_mcp_spec_entry",
        lambda name, **kwargs: dict(managed[name]) if name in managed else None,
    )
    monkeypatch.setattr("kiro_crew.apps.manager.owning_app_for_agent", lambda agent: None)

    def write(spec: dict) -> None:
        (agents_dir / "custom.json").write_text(json.dumps(spec), encoding="utf-8")

    return write


def _claude_names() -> set[str]:
    params = ClaudeCodeMirror().session_params("custom", permission_surface_owned=True)
    return {e["name"] for e in params["mcpServers"]}


def _codex_names() -> set[str]:
    params = codex_projection("custom", session_key="dashboard:chat-1").params
    return set(_by_name(params["mcpServers"]))


@pytest.mark.parametrize("opt_out", _OPT_OUTS)
def test_the_arrays_have_no_opted_out_server_as_on_main(array_agent, opt_out):
    """Claude Code and Codex mount every array element whole and read no
    approval list, so the server's absence is the whole boundary. Main already
    leaves it out; the arrays are the same with the mute step."""
    array_agent(_granted(**opt_out))

    claude, codex = _claude_names(), _codex_names()
    with _as_on_main():
        main_claude, main_codex = _claude_names(), _codex_names()

    assert "example-server" not in claude | codex
    assert "other-server" in claude & codex
    assert (claude, codex) == (main_claude, main_codex)


@pytest.mark.parametrize("opt_out", _OPT_OUTS)
def test_the_array_record_does_not_call_an_opt_out_a_switch_off(array_agent, opt_out):
    """The withhold record names a mute only for a ``disabled`` switch, never for
    the agent's own exclusion; the mute step's ``disabled`` flag must not turn the
    opted-out server into a ``switched_off`` record."""
    from kiro_crew.acp.session_mcp import session_mcp_projection

    array_agent(_granted(**opt_out))

    record = session_mcp_projection("custom", default_crew_servers=True).withheld
    with _as_on_main():
        main_record = session_mcp_projection("custom", default_crew_servers=True).withheld

    assert record == main_record
    assert "example-server" not in dict(record)

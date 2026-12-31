"""Stage 2 of binding a standing MCP tool grant to its server launch: enforce bound grants.

A grant the approval card or the MCP tool list writes is bound to the launch ids of
its server (``hooks.auto_approve_tool_identity_launches``). A bound grant approves
only those launches and is matched case-sensitively; an unbound grant keeps the
stage-1 behaviour (``test_grant_launch_audit.py``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kiro_crew import tool_grant_launch_audit as audit
from kiro_crew.dashboard import always_allow_tool
from kiro_crew.hooks import TOOL_AUTO_APPROVE, HookManager, HooksConfig, ToolCall

REF = "@ops/list"
NPX = {"command": "npx", "args": ["-y", "ops-mcp"]}
OTHER = {"command": "npx", "args": ["-y", "other-mcp"]}


@pytest.fixture
def agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    import kiro_crew.config.paths as paths_mod

    agents = tmp_path / "kiro" / "agents"
    agents.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "_agents_dir_override", lambda: agents)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "crew"))
    audit._reset_for_tests()

    class _Sel:
        def log_api_access(self, **_kw):
            pass

    import kiro_crew.sel as sel_mod

    monkeypatch.setattr(sel_mod, "sel", lambda: _Sel())
    yield agents
    audit._reset_for_tests()


def _spec(agents: Path, entry: dict, server: str = "ops") -> None:
    (agents / "a.json").write_text(
        json.dumps({"name": "a", "tools": ["*"], "mcpServers": {server: entry}})
    )


def _user_mcp(agents: Path, entry: dict) -> None:
    settings = agents.parent / "settings"
    settings.mkdir(exist_ok=True)
    (settings / "mcp.json").write_text(json.dumps({"mcpServers": {"ops": entry}}))


def _id(entry: dict) -> str:
    found = audit.launch_id(entry, "")
    assert found
    return found


def _manager(bindings, grants=(REF,), **extra) -> HookManager:
    return HookManager(
        HooksConfig.from_dict(
            {
                "auto_approve_tool_identities": list(grants),
                "auto_approve_tool_identity_launches": bindings,
                **extra,
            }
        )
    )


def _call(server: str = "ops", tool: str = "list", resolved_agent: str = "a") -> ToolCall:
    return ToolCall(
        title="Look up the fleet",
        mcp_server=server,
        mcp_tool=tool,
        identity_trusted=True,
        resolved_agent=resolved_agent,
    )


def _approved(
    manager: HookManager, call: ToolCall | None = None, alias: str = "a", session_key: str = ""
) -> bool:
    verdict = manager.judge(call or _call(), agent=alias, session_key=session_key)
    audit._wait_for_tests()
    return verdict.action == TOOL_AUTO_APPROVE


def test_a_bound_grant_approves_the_launch_it_was_given_for(agents):
    _spec(agents, NPX)
    assert _approved(_manager({REF: [_id(NPX)]}))


def test_a_bound_grant_asks_when_the_launch_changes(agents):
    _spec(agents, OTHER)
    assert not _approved(_manager({REF: [_id(NPX)]}))
    # Granting again from that session adds its launch.
    assert _approved(_manager({REF: [_id(NPX), _id(OTHER)]}))


def test_an_unbound_grant_keeps_approving_a_changed_launch(agents):
    _spec(agents, NPX)
    manager = _manager({})
    assert _approved(manager)
    _spec(agents, OTHER)
    assert _approved(manager)


def test_a_bound_grant_asks_when_no_definition_is_seen(agents):
    assert not _approved(_manager({REF: [_id(NPX)]}))


@pytest.mark.parametrize("bindings", [{REF: "not-a-list"}, {REF: [1]}, "not-a-map", None])
def test_a_malformed_binding_never_approves(agents, bindings):
    _spec(agents, NPX)
    assert not _approved(_manager(bindings))


def test_a_bound_grant_is_matched_case_sensitively(agents):
    _spec(agents, NPX, server="OPS")
    assert not _approved(_manager({REF: [_id(NPX)]}), _call(server="OPS"))


def test_an_unbound_case_variant_cannot_step_around_a_binding(agents):
    _spec(agents, OTHER)
    # "@OPS/List" alone would approve "@ops/list" case-insensitively.
    manager = _manager({REF: [_id(NPX)]}, grants=(REF, "@OPS/List"))
    assert not _approved(manager)


def test_every_definition_of_the_server_must_be_bound(agents):
    _spec(agents, NPX)
    _user_mcp(agents, OTHER)
    assert not _approved(_manager({REF: [_id(NPX)]}))
    assert _approved(_manager({REF: [_id(NPX), _id(OTHER)]}))


def test_a_url_server_is_bound_to_its_url(agents):
    http = {"type": "http", "url": "https://ops.example/mcp"}
    _spec(agents, http)
    assert _approved(_manager({REF: [_id(http)]}))
    _spec(agents, {"type": "sse", "url": "https://elsewhere.example/sse"})
    assert not _approved(_manager({REF: [_id(http)]}))


def test_confirm_tools_outranks_a_bound_grant(agents):
    _spec(agents, NPX)
    assert not _approved(_manager({REF: [_id(NPX)]}, confirm_tools=["@ops/*"]))


def test_heartbeat_hooks_drop_a_bound_grant(agents):
    from kiro_crew.slack.gateway import _build_heartbeat_hooks

    _spec(agents, NPX)
    assert not _approved(_build_heartbeat_hooks(_manager({REF: [_id(NPX)]})))


# -- the grant writer -------------------------------------------------------


def _hooks(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "crew" / "config.json").read_text()).get("hooks", {})


def test_the_grant_and_its_binding_are_written_together(agents, tmp_path):
    always_allow_tool.write_grant(REF, add=True, launches=("b" * 64,))
    hooks = _hooks(tmp_path)
    assert hooks["auto_approve_tool_identities"] == [REF]
    assert hooks["auto_approve_tool_identity_launches"] == {REF: ["b" * 64]}
    always_allow_tool.write_grant(REF, add=True, launches=("a" * 64,))
    assert _hooks(tmp_path)["auto_approve_tool_identity_launches"] == {REF: ["a" * 64, "b" * 64]}
    always_allow_tool.write_grant("@OPS/List", add=False)
    hooks = _hooks(tmp_path)
    assert hooks["auto_approve_tool_identities"] == []
    assert "auto_approve_tool_identity_launches" not in hooks


def test_a_bound_case_variant_is_stored_with_its_own_binding(agents, tmp_path):
    always_allow_tool.write_grant(REF, add=True, launches=("a" * 64,))
    always_allow_tool.write_grant("@OPS/list", add=True, launches=("b" * 64,))
    hooks = _hooks(tmp_path)
    assert hooks["auto_approve_tool_identities"] == [REF, "@OPS/list"]
    assert hooks["auto_approve_tool_identity_launches"] == {
        REF: ["a" * 64],
        "@OPS/list": ["b" * 64],
    }


def test_a_new_grant_never_inherits_a_left_over_binding(agents, tmp_path):
    config = tmp_path / "crew" / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        json.dumps({"hooks": {"auto_approve_tool_identity_launches": {REF: ["c" * 64]}}})
    )
    always_allow_tool.write_grant(REF, add=True, launches=("a" * 64,))
    assert _hooks(tmp_path)["auto_approve_tool_identity_launches"] == {REF: ["a" * 64]}


def test_a_grant_with_no_readable_launch_is_written_unbound(agents, tmp_path):
    always_allow_tool.write_grant(REF, add=True)
    assert "auto_approve_tool_identity_launches" not in _hooks(tmp_path)


def _card_event(monkeypatch: pytest.MonkeyPatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "kiro_crew.platform.governance._operator_requires_confirmation", lambda r: False
    )
    monkeypatch.setattr("kiro_crew.config.loader.overlay_pins", lambda *k: False)
    return SimpleNamespace(
        mcp_identity_trusted=True,
        mcp_server_name="ops",
        tool_name="list",
        is_shell=False,
        mcp_identity_unreadable=False,
        connection_mcp_identity=None,
        child_low_fidelity=False,
        child_mcp_identity_trusted=False,
        spec_write_cwd="",
    )


def test_the_card_carries_the_launches_its_session_sees(agents, monkeypatch):
    event = _card_event(monkeypatch)
    _spec(agents, NPX)
    fields = always_allow_tool.card_fields(event, resolved_agent="a")
    assert fields[always_allow_tool.FIELD_LAUNCHES] == _id(NPX)
    assert always_allow_tool._card_launches(fields[always_allow_tool.FIELD_LAUNCHES]) == (_id(NPX),)
    assert always_allow_tool._card_launches("not-an-id") == ()


def test_a_launch_read_that_fails_refuses_the_grant_rather_than_writing_it_unbound(
    agents, monkeypatch
):
    event = _card_event(monkeypatch)
    _spec(agents, NPX)

    def _broken(*_a, **_kw):
        raise OSError("unreadable")

    monkeypatch.setattr(audit, "session_launch_ids", _broken)
    with pytest.raises(always_allow_tool.GrantRefused) as refused:
        always_allow_tool.grant_launches("ops", resolved_agent="a")
    assert refused.value.code == always_allow_tool.REFUSAL_LAUNCHES_UNREADABLE
    fields = always_allow_tool.card_fields(event, resolved_agent="a")
    assert fields == {always_allow_tool.FIELD_REFUSAL: "launches_unreadable"}


def test_an_unreadable_settings_file_refuses_the_grant(agents):
    # A server defined only in a file that cannot be parsed must not get an unbound grant.
    settings = agents.parent / "settings"
    settings.mkdir()
    (settings / "mcp.json").write_bytes(b"{ not json")
    with pytest.raises(always_allow_tool.GrantRefused):
        always_allow_tool.grant_launches("ops", resolved_agent="a")
    # The stage-1 observer still reads it as binding nothing.
    assert audit.session_launch_ids("ops", agent="a", work_dir="") == frozenset()


@pytest.mark.parametrize("cwd", ["sub\x00dir", "\udc80"])
def test_a_folder_that_cannot_be_named_names_no_launch(agents, tmp_path, cwd):
    assert audit.launch_id({"command": "./srv", "cwd": cwd}, str(tmp_path)) is None


def test_a_folder_with_a_nul_in_it_names_no_launch(agents, tmp_path):
    # A cloned project's entry must not make the whole read fail: it names no launch,
    # and the server's other definitions still bind.
    assert audit.launch_id({"command": "./srv", "cwd": "sub\x00dir"}, str(tmp_path)) is None
    settings = tmp_path / ".kiro" / "settings"
    settings.mkdir(parents=True)
    (settings / "mcp.json").write_text(
        json.dumps({"mcpServers": {"ops": {"command": "./srv", "cwd": "sub\x00dir"}}})
    )
    _user_mcp(agents, NPX)
    launches = always_allow_tool.grant_launches("ops", resolved_agent="a", work_dir=str(tmp_path))
    assert launches == (_id(NPX),)


# -- one agent for writing and checking --------------------------------------


@pytest.fixture
def default_template(monkeypatch: pytest.MonkeyPatch):
    """Publish ``a`` as the configured default template, as a config load would."""
    import kiro_crew.config.loader as loader

    monkeypatch.setattr(loader, "agent_alias_snapshot", lambda: (frozenset(), "a", True))
    monkeypatch.setattr(loader, "dispatch_kiro_agent", lambda name: name)


def test_the_gate_reads_the_agent_that_serves_the_session_not_the_alias(agents):
    _spec(agents, NPX)
    manager = _manager({REF: [_id(NPX)]})
    # The slot's alias names no spec; the resolved agent is the one that runs.
    assert _approved(manager, _call(resolved_agent="a"), alias="my-alias")


def test_a_served_agent_checks_a_bound_grant_as_a_resolved_one_does(agents):
    # Slack threads and nudge turns, background turns, subagents and the task runner
    # stamp only ``served_agent``; it is read the same way.
    import dataclasses

    _spec(agents, NPX)
    (agents / "b.json").write_text(
        json.dumps({"name": "b", "tools": ["*"], "mcpServers": {"ops": OTHER}})
    )
    manager = _manager({REF: [_id(NPX)]})
    served = dataclasses.replace(_call(resolved_agent=""), served_agent="a")
    assert _approved(manager, served, alias="my-alias")
    assert not _approved(manager, dataclasses.replace(served, served_agent="b"), alias="a")


def test_a_bot_worker_served_agent_approves_a_bound_grant_as_before(agents):
    # A Bot's worker mounts its Bot's own servers onto the worker base at projection
    # time, so the base the reader sees names none of them; its binding is not checked.
    import dataclasses

    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    (agents / f"{MATE_WORKER_AGENT}.json").write_text(
        json.dumps({"name": MATE_WORKER_AGENT, "tools": ["*"], "mcpServers": {}})
    )
    manager = _manager({REF: [_id(NPX)]})
    worker = dataclasses.replace(_call(resolved_agent=""), served_agent=MATE_WORKER_AGENT)
    assert _approved(manager, worker, alias="my-alias")
    # A dashboard chat resolved to that agent still checks the binding.
    assert not _approved(manager, _call(resolved_agent=MATE_WORKER_AGENT), alias="my-alias")


@pytest.fixture
def bot_worker(agents, monkeypatch: pytest.MonkeyPatch):
    """A Crew Bot worker whose merged spec mounts what the test puts in the dict."""
    import kiro_crew.config.paths as paths_mod
    import kiro_crew.mate_worker as mate_worker

    mates = agents.parent / "mates" / "agents"
    mates.mkdir(parents=True)
    (mates / f"{mate_worker.MATE_WORKER_AGENT}.json").write_text(
        json.dumps({"name": mate_worker.MATE_WORKER_AGENT, "tools": ["*"], "mcpServers": {}})
    )
    monkeypatch.setattr(paths_mod, "_mate_agents_dir_override", lambda: mates)
    merged: dict = {}

    def _merge(base, session_key, **_kw):
        if session_key != "dashboard:worker-1":
            raise mate_worker.WorkerKitUnreadable("no record")
        return {**base, "mcpServers": dict(merged)}

    monkeypatch.setattr(mate_worker, "worker_session_spec", _merge)
    return merged


def test_a_bot_worker_checks_a_bound_grant_against_its_merged_spec(agents, bot_worker):
    import dataclasses

    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    manager = _manager({REF: [_id(NPX)]})
    worker = dataclasses.replace(_call(resolved_agent=""), served_agent=MATE_WORKER_AGENT)
    bot_worker["ops"] = NPX
    assert _approved(manager, worker, alias="my-alias", session_key="dashboard:worker-1")
    # The Bot's own file mounts another server under the granted name: the call asks.
    bot_worker["ops"] = OTHER
    assert not _approved(manager, worker, alias="my-alias", session_key="dashboard:worker-1")
    # A worker whose merged spec cannot be built is unknown: the call asks.
    assert not _approved(manager, worker, alias="my-alias", session_key="dashboard:other")


def test_a_bot_worker_card_binds_the_launches_of_its_merged_spec(agents, bot_worker):
    from kiro_crew.mate_worker import MATE_WORKER_AGENT

    bot_worker["ops"] = NPX
    launches = always_allow_tool.grant_launches(
        "ops", resolved_agent=MATE_WORKER_AGENT, session_key="dashboard:worker-1"
    )
    assert launches == (_id(NPX),)
    worker = _call(resolved_agent=MATE_WORKER_AGENT)
    assert _approved(_manager({REF: list(launches)}), worker, session_key="dashboard:worker-1")


def test_a_call_with_no_resolved_agent_approves_a_bound_grant_as_before(agents, default_template):
    # A surface that stamps no served agent (the other chat channels, the CLI chat):
    # the binding is not checked, and the default template is not assumed in its place.
    _spec(agents, OTHER)
    spec_less = _call(resolved_agent="")
    assert _approved(_manager({REF: [_id(NPX)]}), spec_less, alias="a")
    # The same call from a surface that names its agent still asks on a changed launch.
    assert not _approved(_manager({REF: [_id(NPX)]}), _call(resolved_agent="a"), alias="a")


def test_a_call_with_no_resolved_agent_matches_a_bound_grant_case_insensitively(agents):
    manager = _manager({REF: [_id(NPX)]})
    assert _approved(manager, _call(server="OPS", resolved_agent=""))
    assert not _approved(manager, _call(server="OPS", resolved_agent="a"))


def test_a_call_with_no_resolved_agent_still_needs_the_grant(agents):
    manager = _manager({REF: [_id(NPX)]})
    assert not _approved(manager, _call(tool="other", resolved_agent=""))


def test_the_tool_list_toggle_binds_the_default_templates_launches(agents, default_template):
    _spec(agents, NPX)
    launches = always_allow_tool.grant_launches("ops", resolved_agent="")
    assert launches == (_id(NPX),)
    # A session served by the default template is approved by that grant.
    assert _approved(_manager({REF: list(launches)}), _call(resolved_agent="a"), alias="")


def test_a_commented_mcp_json_still_binds_and_approves(agents):
    settings = agents.parent / "settings"
    settings.mkdir()
    (settings / "mcp.json").write_text(
        '{\n  // the fleet server\n  "mcpServers": {"ops": ' + json.dumps(NPX) + ",},\n}\n"
    )
    assert always_allow_tool.grant_launches("ops", resolved_agent="a") == (_id(NPX),)
    assert _approved(_manager({REF: [_id(NPX)]}))


@pytest.mark.parametrize("raw", [b"{ not json", b'{"mcpServers": {"ops": "\xff"}}'])
def test_a_settings_file_that_cannot_be_read_makes_a_bound_grant_ask(agents, raw):
    _spec(agents, NPX)
    manager = _manager({REF: [_id(NPX)]})
    assert _approved(manager)
    settings = agents.parent / "settings"
    settings.mkdir()
    (settings / "mcp.json").write_bytes(raw)
    assert not _approved(manager)


def test_with_no_known_agent_a_bound_grant_asks(agents, monkeypatch):
    import asyncio

    import kiro_crew.config.loader as loader

    monkeypatch.setattr(loader, "agent_alias_snapshot", lambda: (frozenset(), "", False))

    async def _on_loop() -> str:
        return audit.grant_agent("")

    # A cold snapshot on the event loop is not loaded there: no agent is known.
    assert asyncio.run(_on_loop()) == ""
    assert not audit.bound_launch_holds("ops", frozenset({_id(NPX)}), agent="", work_dir="")


# -- the settings cache never outlives a rewrite -----------------------------


def test_a_same_size_rewrite_with_the_mtime_restored_is_seen(agents):
    import os

    same_size = {"command": "npx", "args": ["-y", "evl-mcp"]}
    assert len(json.dumps(same_size)) == len(json.dumps(NPX))
    _user_mcp(agents, NPX)
    path = agents.parent / "settings" / "mcp.json"
    manager = _manager({REF: [_id(NPX)]})
    assert _approved(manager)
    before = path.stat()
    _user_mcp(agents, same_size)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    assert not _approved(manager)

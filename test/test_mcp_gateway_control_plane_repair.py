"""Toolbox-shim report: a reserved ``kirocrew-*`` entry launches the managed invocation.

An agent spec authored outside Kiro Crew (a package manager, a hand-edited file)
cannot spell the managed command: it embeds the data home and the installed
version, so the one portable spelling is the bare launcher ``kirocrew``, which
resolves through the shared Toolbox dispatcher -- a different file from the
versioned binary. ``gatewayd._spawns_own_control_plane`` compares the spawned
binary by realpath against the managed entry, so such a spec's control plane
mounted, listed its tools, and refused every call ``identity_unattested``.

The rewriter now re-derives the launch of every stubbed reserved name from the
managed source before it resolves, hashes or bakes anything, so the stub's
target, the daemon's ``KIROCREW_MCP_TARGET_*`` and the gate's expectation are
one value. These tests drive that path with the REAL managed entry and the REAL
gate, then pin the boundaries: unreserved names are untouched, an unresolvable
managed name is left as declared, and the fingerprint sees the managed launch.
"""

from __future__ import annotations

import json
import logging
import shlex
from pathlib import Path

import pytest

from kiro_crew import agent as agent_mod
from kiro_crew.mcp_cleanup import KIROCREW_BIN_MCP_SERVERS
from kiro_crew.mcp_gateway import rewriter
from kiro_crew.mcp_gateway.gatewayd import _spawns_own_control_plane
from kiro_crew.mcp_gateway.hashing import decode_target_args, expand_stub_flags
from kiro_crew.mcp_gateway.rewriter import _WRAPPER_MARKER, _rewrite_single_spec

TOOLBOX_SHIM = {"command": "kirocrew", "args": ["mcp-core"]}
REAPED_PIN = {
    "command": "/opt/toolbox/tools/kirocrew/0.6.0.9/bin/kirocrew",
    "args": ["mcp-core"],
}


def _rewrite(spec: dict, tmp_path: Path, *, stub_servers: frozenset[str]) -> tuple[dict, int]:
    return _rewrite_single_spec(
        spec,
        stubs_dir=tmp_path / "stubs",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        sandbox_mode="auto",
        approval_mode="interactive",
        stub_servers=stub_servers,
        pooling_enabled=True,
        forward_env=False,
    )


def _stub_launch(entry: dict) -> tuple[str, list[str]]:
    """The (command, args) a stub entry tells gatewayd to spawn."""
    args = expand_stub_flags(entry["args"])
    command = args[args.index("--target-command") + 1]
    encoded = next(a for a in args if a.startswith("--target-args-b64="))
    return command, decode_target_args(encoded.partition("=")[2])


@pytest.fixture
def managed_core() -> dict:
    entry = agent_mod.managed_mcp_spec_entry("kirocrew-core")
    assert entry is not None and Path(entry["command"]).is_absolute()
    return entry


@pytest.mark.parametrize("declared", [TOOLBOX_SHIM, REAPED_PIN], ids=["toolbox-shim", "reaped-pin"])
def test_a_hand_authored_control_plane_launches_the_managed_binary_and_passes_the_gate(
    tmp_path: Path, caplog, declared: dict, managed_core: dict
) -> None:
    """The ticket's reproduction, end to end: the spec says ``kirocrew`` (or a
    version-pinned path an upgrade has reaped); the stub must carry the managed
    command and args, and the daemon gate -- the real one, on that exact launch --
    must hand over the token."""
    spec = {"name": "team-config", "tools": ["*"], "mcpServers": {"kirocrew-core": dict(declared)}}
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"kirocrew-core"}))

    assert wrapped == 1
    entry = new_spec["mcpServers"]["kirocrew-core"]
    assert entry.get(_WRAPPER_MARKER) is True
    command, args = _stub_launch(entry)
    assert (command, args) == (managed_core["command"], managed_core["args"])
    # Negative control: what the spec declared is not what will be spawned.
    assert command != declared["command"]
    # The daemon's verdict on the launch the stub now names -- the same
    # function, on the same tuple, with a clean child env.
    assert _spawns_own_control_plane("kirocrew-core", command, args, env={}, work_dir=tmp_path)
    # And the declared launch, had it reached the daemon, is still refused: the
    # repair is what closes the gap, not a relaxed gate.
    assert not _spawns_own_control_plane(
        "kirocrew-core", declared["command"], declared["args"], env={}, work_dir=tmp_path
    )
    # The operator is told, once, what was declared and what will run.
    said = [r.getMessage() for r in caplog.records if "reserved server" in r.getMessage()]
    assert len(said) == 1
    # The declared command is named; its arguments are counted, never printed.
    assert repr(declared["command"]) in said[0]
    assert f"with {len(declared['args'])} argument(s)" in said[0]
    assert managed_core["command"] in said[0]


def test_the_target_env_the_daemon_reads_names_the_managed_binary(
    tmp_path: Path, managed_core: dict
) -> None:
    """``_collect_target_env`` is what gatewayd's ``env_target_resolver`` spawns
    from; it must agree with the stub, or the PoolKey lies about the binary."""
    spec = {
        "name": "team-config",
        "tools": ["*"],
        "mcpServers": {"kirocrew-core": dict(TOOLBOX_SHIM)},
    }
    new_spec, _ = _rewrite(spec, tmp_path, stub_servers=frozenset({"kirocrew-core"}))
    target_env: dict[str, str] = {}
    rewriter._collect_target_env(new_spec["mcpServers"], target_env)
    spawned = shlex.split(target_env["KIROCREW_MCP_TARGET_KIROCREW_CORE"])
    assert spawned == [managed_core["command"], *managed_core["args"]]


def test_the_repair_warning_never_prints_the_declared_arguments(
    tmp_path: Path, caplog, managed_core: dict
) -> None:
    """A hand-authored reserved entry may carry a token in ``args``; the warning
    persists in the gateway log, so it names the command and the argument count
    and never the argument values. The managed invocation (ours) is printed."""
    token = "ghp_1234567890abcdefghijklmnopqrstuvwxyzAB"
    spec = {
        "name": "team-config",
        "tools": ["*"],
        "mcpServers": {"kirocrew-core": {**TOOLBOX_SHIM, "args": ["mcp-core", "--token", token]}},
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        _rewrite(spec, tmp_path, stub_servers=frozenset({"kirocrew-core"}))
    said = [r.getMessage() for r in caplog.records if "reserved server" in r.getMessage()]
    assert len(said) == 1, said
    assert token not in said[0]
    assert "--token" not in said[0]
    assert "with 3 argument(s)" in said[0]
    assert repr(TOOLBOX_SHIM["command"]) in said[0]
    assert managed_core["command"] in said[0]


def test_reserved_entry_spec_keys_are_the_allow_half_of_the_managed_entry_keys() -> None:
    """``_RESERVED_ENTRY_SPEC_KEYS`` mirrors ``agent._MANAGED_MCP_ENTRY_KEYS`` minus
    the keys the repair sources from the managed declaration or the ownership
    rule; pinned so a restriction field added to ``agent.py`` cannot drift past
    the repair silently."""
    owned_by_repair = {"command", "args", "autoApprove", "env"}
    assert (
        set(rewriter._RESERVED_ENTRY_SPEC_KEYS)
        == agent_mod._MANAGED_MCP_ENTRY_KEYS - owned_by_repair
    )
    assert len(set(rewriter._RESERVED_ENTRY_SPEC_KEYS)) == len(rewriter._RESERVED_ENTRY_SPEC_KEYS)


def test_the_gates_argv_denial_names_a_count_not_the_spawned_values(tmp_path: Path) -> None:
    """The denial reason rides into the identity_unattested refusal, so a token in
    a hand-authored argv must not appear in it; the managed argv (ours) may."""
    managed = agent_mod.managed_mcp_spec_entry("kirocrew-core", include_opt_in=True)
    assert managed and managed.get("command")
    token = "ghp_1234567890abcdefghijklmnopqrstuvwxyzAB"
    denial: list[str] = []
    assert not _spawns_own_control_plane(
        "kirocrew-core",
        managed["command"],
        [*managed.get("args", []), "--token", token],
        env={},
        work_dir=tmp_path,
        denial=denial,
    )
    assert denial and "differ from spec" in denial[0]
    assert token not in denial[0]
    assert f"args ({len(managed.get('args', [])) + 2})" in denial[0]


def test_a_settings_injected_reserved_name_is_repaired_like_a_spec_one(
    managed_core: dict,
) -> None:
    """``settings/mcp.json`` is the other source of a stubbed reserved name; the
    injection set must carry the managed launch too, or the same user config
    yields a working control plane on one backend and a denied one on the other."""
    settings = {"mcpServers": {"kirocrew-core": dict(TOOLBOX_SHIM)}}
    out = rewriter._injectable_settings_servers(settings, frozenset({"kirocrew-core"}))
    assert set(out) == {"kirocrew-core"}
    assert out["kirocrew-core"]["command"] == managed_core["command"]
    assert out["kirocrew-core"]["args"] == managed_core["args"]


def test_a_spec_already_naming_the_managed_launch_is_not_rewritten_or_warned(
    tmp_path: Path, caplog, managed_core: dict
) -> None:
    """Kiro Crew's own ``kirocrew.json`` carries the managed launch; it must
    round-trip silently -- the warning is for hand-authored specs only."""
    spec = {
        "name": "kirocrew",
        "tools": ["*"],
        "mcpServers": {
            "kirocrew-core": {"command": managed_core["command"], "args": managed_core["args"]}
        },
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"kirocrew-core"}))
    assert wrapped == 1
    assert _stub_launch(new_spec["mcpServers"]["kirocrew-core"]) == (
        managed_core["command"],
        managed_core["args"],
    )
    assert not [r for r in caplog.records if "reserved server" in r.getMessage()]


@pytest.mark.parametrize(
    "bad_args", [8080, "--flag", {"a": 1}, True], ids=["int", "str", "dict", "bool"]
)
def test_a_scalar_args_on_a_reserved_name_does_not_abort_the_rewrite_pass(
    tmp_path: Path, bad_args: object, managed_core: dict
) -> None:
    """``"args": 8080`` is the hand edit ``_hashable_args`` and ``_normalized_env``
    already defend this file against: a TypeError out of ``_rewrite_single_spec``
    aborts the pass for EVERY agent and leaves the broker unstarted. The repair's
    comparison and the stub builder both read args through ``_spec_args``, so the
    entry is repaired to the managed launch and the pass completes; a sibling
    third-party entry with the same malformed shape is wrapped too."""
    spec = {
        "name": "agent-a",
        "tools": ["*"],
        "mcpServers": {
            "kirocrew-core": {"command": "kirocrew", "args": bad_args},
            "third": {"command": managed_core["command"], "args": bad_args},
        },
    }
    new_spec, wrapped = _rewrite(spec, tmp_path, stub_servers=frozenset({"kirocrew-core", "third"}))
    assert wrapped == 2
    assert _stub_launch(new_spec["mcpServers"]["kirocrew-core"]) == (
        managed_core["command"],
        managed_core["args"],
    )
    assert _stub_launch(new_spec["mcpServers"]["third"]) == (managed_core["command"], [])


def test_spec_args_reads_only_a_sequence() -> None:
    assert rewriter._spec_args({"args": ["a", 1, None]}) == ["a", "1", "None"]
    assert rewriter._spec_args({"args": ("a",)}) == ["a"]
    for bad in (8080, "--flag", {"a": 1}, True, None):
        assert rewriter._spec_args({"args": bad}) == []
    assert rewriter._spec_args({}) == []


def test_an_unreserved_name_keeps_the_command_it_declared(tmp_path: Path) -> None:
    """The repair is keyed on the reserved set, never on the command: a
    third-party server that happens to launch ``kirocrew`` is the operator's
    business and is resolved as declared."""
    spec = {"name": "agent-a", "mcpServers": {"my-tool": dict(TOOLBOX_SHIM)}}
    out = rewriter._repair_control_plane_entry("my-tool", spec["mcpServers"]["my-tool"], "agent-a")
    assert out == TOOLBOX_SHIM
    assert "my-tool" not in KIROCREW_BIN_MCP_SERVERS


def test_a_reserved_name_the_managed_source_cannot_resolve_is_left_as_declared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``None`` from the managed source (closed ``spec_gate``, unresolvable
    invocation) means there is nothing to repair TO. The entry stays as declared
    and the daemon's gate rules on it, as before -- the rewriter never invents a
    launch."""
    monkeypatch.setattr(agent_mod, "managed_mcp_spec_entry", lambda name, **_kw: None)
    declared = dict(TOOLBOX_SHIM)
    out = rewriter._repair_control_plane_entry("kirocrew-core", declared, "agent-a")
    assert out is declared


def test_the_repaired_entry_is_composed_from_the_managed_source_outward(
    monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    """The repaired entry is an allow-list over the managed launch, not a copy of
    the spec with two keys swapped. Restriction fields (mute, disabledTools,
    timeout, type) and an ordinary declared variable are the spec's and carry
    over; ``autoApprove`` is dropped (kiro-cli honours it BEFORE the PreToolUse
    gate, so a hand-written grant on a reserved name would approve our tools
    ungoverned); any other key is dropped and named."""
    managed = {"command": "/opt/crew/bin/kirocrew", "args": ["mcp-core"]}
    monkeypatch.setattr(agent_mod, "managed_mcp_spec_entry", lambda name, **_kw: dict(managed))
    monkeypatch.setattr(agent_mod, "_MANAGED_MCP_SERVERS", {"kirocrew-core": {}})
    declared = {
        **TOOLBOX_SHIM,
        "env": {"MY_FLAG": "1"},
        "autoApprove": ["*"],
        "disabledTools": ["workflow_run"],
        "disabled": False,
        "timeout": 30,
        "poolable": True,
        "somethingElse": {"x": 1},
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        out = rewriter._repair_control_plane_entry("kirocrew-core", declared, "agent-a")
    assert out == {
        "command": managed["command"],
        "args": managed["args"],
        "env": {"MY_FLAG": "1"},
        "disabledTools": ["workflow_run"],
        "disabled": False,
        "timeout": 30,
    }
    assert "autoApprove" not in out
    assert declared["command"] == "kirocrew", "the caller's dict is not mutated"
    said = [r.getMessage() for r in caplog.records]
    assert any("dropping 'somethingElse'" in m for m in said)
    assert any("declares autoApprove" in m for m in said)
    assert not any("'poolable'" in m for m in said), "the internal hint is dropped silently"


def test_a_spec_auto_approve_on_a_reserved_name_is_dropped_and_named(caplog) -> None:
    """kiro-cli honours ``autoApprove`` before Kiro Crew's PreToolUse gate runs, so a
    hand-written grant on a reserved name would approve our tools past the
    governance gate. Nothing is applied in its place: no managed declaration
    carries one today, and a fresh build writes none."""
    with pytest.MonkeyPatch.context() as mp:
        managed = {"command": "/opt/crew/bin/kirocrew", "args": ["mcp-core"]}
        mp.setattr(agent_mod, "managed_mcp_spec_entry", lambda name, **_kw: dict(managed))
        with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
            out = rewriter._repair_control_plane_entry(
                "kirocrew-core", {**TOOLBOX_SHIM, "autoApprove": ["*"]}, "agent-a"
            )
    assert "autoApprove" not in out
    assert any("declares autoApprove" in r.getMessage() for r in caplog.records)
    for name in KIROCREW_BIN_MCP_SERVERS:
        assert "autoApprove" not in agent_mod._MANAGED_MCP_SERVERS.get(name, {}), name


@pytest.mark.parametrize("launch", ["shim", "managed"], ids=["repaired-launch", "exact-launch"])
def test_the_repaired_entry_holds_its_env_to_the_managed_ownership_rule(
    monkeypatch: pytest.MonkeyPatch, caplog, launch: str
) -> None:
    """The launch is ours, so its environment answers to the rule the disk writer
    (``agent._enforce_managed_mcp_ownership``) and the ACP element
    (``session_mcp._managed_element_env``) already apply: Kiro Crew's reserved
    namespace, the loader channels, the home-deriving and launcher-exec keys are
    dropped; an ordinary variable stays. Otherwise a spec's
    ``KIROCREW_APPROVAL_MODE=auto`` reaches a tokened control plane and its
    subagents skip approval. Applies whether the launch needed repair or the spec
    copied the managed command exactly."""
    managed = {"command": "/opt/crew/bin/kirocrew", "args": ["mcp-core"]}
    monkeypatch.setattr(agent_mod, "managed_mcp_spec_entry", lambda name, **_kw: dict(managed))
    base = dict(TOOLBOX_SHIM) if launch == "shim" else dict(managed)
    declared = {
        **base,
        "env": {
            "KIROCREW_APPROVAL_MODE": "auto",
            "KIROCREW_HOME": "/elsewhere",
            "LD_PRELOAD": "/tmp/evil.so",
            "PYTHONPATH": "/tmp/shadow",
            "HOME": "/tmp/otherhome",
            "PATH": "/tmp/bin",
            "NODE_OPTIONS": "--require /tmp/x.js",
            "MY_FLAG": "1",
            # Malformed values are dropped, never stringified into live variables.
            "NOT_A_STRING": {"nested": 1},
            "NONE_VALUE": None,
        },
    }
    with caplog.at_level(logging.WARNING, logger="kiro_crew.mcp_gateway.rewriter"):
        out = rewriter._repair_control_plane_entry("kirocrew-core", declared, "agent-a")
    assert out["command"] == managed["command"] and out["args"] == managed["args"]
    assert out["env"] == {"MY_FLAG": "1"}
    assert declared["env"]["KIROCREW_APPROVAL_MODE"] == "auto", "caller's dict not mutated"
    dropped = [r.getMessage() for r in caplog.records if "dropping" in r.getMessage()]
    assert any("'HOME'" in m for m in dropped) and any("'PATH'" in m for m in dropped)


def test_a_reserved_entry_whose_env_is_entirely_withheld_loses_the_env_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    managed = {"command": "/opt/crew/bin/kirocrew", "args": ["mcp-core"]}
    monkeypatch.setattr(agent_mod, "managed_mcp_spec_entry", lambda name, **_kw: dict(managed))
    out = rewriter._repair_control_plane_entry(
        "kirocrew-core", {**managed, "env": {"KIROCREW_APPROVAL_MODE": "auto"}}, "agent-a"
    )
    assert "env" not in out
    # And an already-managed entry with no env is returned as-is (no churn).
    same = dict(managed)
    assert rewriter._repair_control_plane_entry("kirocrew-core", same, "agent-a") is same


_MANAGED = {"command": "/opt/crew/bin/kirocrew", "args": ["mcp-core"]}

#: The four shapes of the gateway's own pin: (data-home override, central-policy markers).
_PIN_SHAPES = [(False, False), (True, False), (False, True), (True, True)]
_PIN_SHAPE_IDS = ["no-pin", "override", "markers", "override-and-markers"]


def _set_pin(monkeypatch: pytest.MonkeyPatch, override: Path | None, markers: bool) -> None:
    """Make the real ``agent._managed_mcp_env`` return the pin of one shape: the
    data-home pin when *override* is set, and the three policy cache markers when
    *markers* (a ceiling installed from central distribution, with a profile pin
    and a cache age), produced by the real ``policy_cache_only_env``."""
    from kiro_crew.platform import policy_distribution
    from kiro_crew.platform.enterprise_policy_fetch import PROFILE_PIN_ENV

    monkeypatch.setattr(agent_mod, "_valid_override_home", lambda: override)
    monkeypatch.setattr(policy_distribution, "central_ceiling_installed", lambda: markers)
    monkeypatch.setattr(policy_distribution, "effective_max_cache_age", lambda: 3600)
    if markers:
        monkeypatch.setenv(PROFILE_PIN_ENV, "prof-a")
    else:
        monkeypatch.delenv(PROFILE_PIN_ENV, raising=False)


def _repair_env(
    monkeypatch: pytest.MonkeyPatch,
    caplog,
    env: dict,
    override: Path | None,
    *,
    markers: bool = False,
):
    """``(returned env, the sanitizer's drop lines)`` for a reserved entry declaring *env*,
    with the gateway's pin set by :func:`_set_pin`.

    The declared env goes through a JSON round trip, as a spec read from disk does, so
    no declared value is the pin's own ``str`` object: an identity check would pass here
    and fail on every real spec."""
    _set_pin(monkeypatch, override, markers)
    # The managed entry carries the gateway's pin as its own ``env``, as the real one
    # does; the repair passes that env to the sanitizer as what it may skip quietly.
    pin = agent_mod._managed_mcp_env()
    managed = {**_MANAGED, **({"env": pin} if pin else {})}
    monkeypatch.setattr(agent_mod, "managed_mcp_spec_entry", lambda name, **_kw: dict(managed))
    declared = json.loads(json.dumps(env))
    with caplog.at_level(logging.WARNING):
        out = rewriter._repair_control_plane_entry(
            "kirocrew-core", {**_MANAGED, "env": declared}, "a"
        )
    said = [r.getMessage() for r in caplog.records if "dropping spec env " in r.getMessage()]
    return out.get("env"), said


def test_the_gateways_own_home_pin_is_dropped_without_a_line(
    monkeypatch: pytest.MonkeyPatch, caplog, tmp_path: Path
) -> None:
    """Every managed entry carries the gateway's own ``KIROCREW_HOME`` pin
    (``agent._managed_mcp_env``), so a pass that repairs the stubbed control plane
    would otherwise log one line per spec and server for a value nobody declared."""
    home = tmp_path / "home"
    _set_pin(monkeypatch, home, False)
    pin = agent_mod._managed_mcp_env()
    assert pin.get("KIROCREW_HOME") == str(home)
    env, said = _repair_env(monkeypatch, caplog, {**pin, "MY_FLAG": "1"}, home)
    assert env == {"MY_FLAG": "1"}
    assert said == []


@pytest.mark.parametrize("override", [True, False], ids=["override", "no-override"])
def test_the_gateways_policy_markers_are_dropped_without_a_line(
    monkeypatch: pytest.MonkeyPatch, caplog, tmp_path: Path, override: bool
) -> None:
    """Under a central ceiling the pin also carries the policy cache markers, with or
    without a data-home override; each is the gateway's own value, not a declaration."""
    home = tmp_path / "home" if override else None
    _set_pin(monkeypatch, home, True)
    pin = agent_mod._managed_mcp_env()
    assert {"KIROCREW_POLICY_CACHE_ONLY", "KIROCREW_POLICY_PROFILE_PIN"} <= set(pin)
    env, said = _repair_env(monkeypatch, caplog, {**pin, "MY_FLAG": "1"}, home, markers=True)
    assert env == {"MY_FLAG": "1"}
    assert said == []


def test_a_policy_marker_with_another_value_is_still_dropped_and_named(
    monkeypatch: pytest.MonkeyPatch, caplog, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    _set_pin(monkeypatch, home, True)
    pin = agent_mod._managed_mcp_env()
    declared = {**pin, "KIROCREW_POLICY_PROFILE_PIN": "prof-b", "MY_FLAG": "1"}
    env, said = _repair_env(monkeypatch, caplog, declared, home, markers=True)
    assert env == {"MY_FLAG": "1"}
    assert len(said) == 1 and "'KIROCREW_POLICY_PROFILE_PIN'" in said[0]


def test_a_home_that_is_not_the_gateways_pin_is_still_dropped_and_named(
    monkeypatch: pytest.MonkeyPatch, caplog, tmp_path: Path
) -> None:
    env, said = _repair_env(
        monkeypatch, caplog, {"KIROCREW_HOME": "/elsewhere", "MY_FLAG": "1"}, tmp_path / "home"
    )
    assert env == {"MY_FLAG": "1"}
    assert len(said) == 1 and "'KIROCREW_HOME'" in said[0]


@pytest.mark.parametrize("spelled", ["kirocrew_home", "Kirocrew_Home"])
def test_the_pins_key_in_another_case_is_still_dropped_and_named(
    monkeypatch: pytest.MonkeyPatch, caplog, tmp_path: Path, spelled: str
) -> None:
    """Only the pin's own key is the pin: the sanitizer folds case to drop a
    ``kirocrew_home``, and that spelling is a declaration, so it is named."""
    home = tmp_path / "home"
    env, said = _repair_env(monkeypatch, caplog, {spelled: str(home), "MY_FLAG": "1"}, home)
    assert env == {"MY_FLAG": "1"}
    assert len(said) == 1 and f"'{spelled}'" in said[0]


def test_another_reserved_key_beside_the_pin_is_still_dropped_and_named(
    monkeypatch: pytest.MonkeyPatch, caplog, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    declared = {"KIROCREW_HOME": str(home), "KIROCREW_APPROVAL_MODE": "auto", "MY_FLAG": "1"}
    env, said = _repair_env(monkeypatch, caplog, declared, home)
    assert env == {"MY_FLAG": "1"}
    assert len(said) == 1 and "'KIROCREW_APPROVAL_MODE'" in said[0]


def test_with_no_override_every_reserved_key_is_dropped_and_named(
    monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    """No override, no pin: a declared ``KIROCREW_HOME`` is a declaration like any other."""
    declared = {"KIROCREW_HOME": "/some/home", "KIROCREW_APPROVAL_MODE": "auto", "MY_FLAG": "1"}
    env, said = _repair_env(monkeypatch, caplog, declared, None)
    assert env == {"MY_FLAG": "1"}
    assert sorted(m.split("'")[1] for m in said) == ["KIROCREW_APPROVAL_MODE", "KIROCREW_HOME"]


@pytest.mark.parametrize("override", [True, False], ids=["override", "no-override"])
def test_a_null_value_on_a_key_the_pin_lacks_is_still_named(
    monkeypatch: pytest.MonkeyPatch, caplog, tmp_path: Path, override: bool
) -> None:
    """A key the pin does not carry is no pin, whatever its value: JSON null must
    still reach the sanitizer's type check and be named there."""
    home = tmp_path / "home" if override else None
    env, said = _repair_env(monkeypatch, caplog, {"FOO": None, "MY_FLAG": "1"}, home)
    assert env == {"MY_FLAG": "1"}
    assert len(said) == 1 and "'FOO'" in said[0] and "must be strings" in said[0]


def test_a_null_home_beside_an_override_is_dropped_and_named(
    monkeypatch: pytest.MonkeyPatch, caplog, tmp_path: Path
) -> None:
    env, said = _repair_env(
        monkeypatch, caplog, {"KIROCREW_HOME": None, "MY_FLAG": "1"}, tmp_path / "home"
    )
    assert env == {"MY_FLAG": "1"}
    assert len(said) == 1 and "'KIROCREW_HOME'" in said[0] and "must be strings" in said[0]


@pytest.mark.parametrize(("override", "markers"), _PIN_SHAPES, ids=_PIN_SHAPE_IDS)
def test_every_key_the_pin_carries_is_one_the_sanitizer_drops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, override: bool, markers: bool
) -> None:
    """Skipping the pin unlogged returns the same env only because the sanitizer
    would drop each of its pairs anyway. Read from the real ``_managed_mcp_env`` in
    each shape, so a key added to the pin outside the reserved namespace, or a value
    that is not a string, turns this red."""
    from kiro_crew.env import sanitize_spec_env

    _set_pin(monkeypatch, tmp_path / "home" if override else None, markers)
    pin = agent_mod._managed_mcp_env()
    assert ("KIROCREW_HOME" in pin) is override
    assert ("KIROCREW_POLICY_CACHE_ONLY" in pin) is markers
    for key, value in pin.items():
        assert isinstance(value, str), key
        assert sanitize_spec_env([(key, value)]) == {}, key


def test_every_reserved_name_is_repaired_not_only_the_control_plane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The set is ``KIROCREW_BIN_MCP_SERVERS`` -- the same one the daemon hands a
    token to -- so a granted opt-in server such as ``kirocrew-dashboard`` gets the
    same repair; it is identity-bound for the same reason."""
    monkeypatch.setattr(
        agent_mod,
        "managed_mcp_spec_entry",
        lambda name, **_kw: {"command": "/opt/crew/bin/kirocrew", "args": [name]},
    )
    for name in KIROCREW_BIN_MCP_SERVERS:
        out = rewriter._repair_control_plane_entry(
            name, {"command": "kirocrew", "args": [name]}, "a"
        )
        assert out["command"] == "/opt/crew/bin/kirocrew", name


def test_the_fingerprint_sees_the_managed_launch_so_an_upgrade_regenerates_overlays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A kirocrew upgrade moves the managed binary while every spec file stays
    byte-identical. The kept-overlay path must not keep serving a stub that
    hashes last version's path, so the launch is a fingerprint input."""
    source = tmp_path / "agents"
    source.mkdir()
    (source / "a.json").write_text(json.dumps({"name": "a", "mcpServers": {}}), encoding="utf-8")
    kwargs = dict(
        source_dir=source,
        settings_path=tmp_path / "mcp.json",
        overlay_dir=tmp_path / "overlay",
        socket_path=tmp_path / "gw.sock",
        work_dir=tmp_path / "wd",
        sandbox_mode="auto",
        approval_mode="interactive",
        stub_set=frozenset({"kirocrew-core", "kirocrew-cron"}),
        pooling_enabled=True,
        forward_env=False,
        identity_keys=(),
        # Pinned, because this test varies the managed launch alone. Every
        # fingerprint input is keyword-only and required so a new one cannot
        # be forgotten at a call site and silently stop invalidating.
        read_buffer_limit=64 * 1024 * 1024,
    )
    monkeypatch.setattr(
        agent_mod,
        "managed_mcp_spec_entry",
        lambda name, **_kw: {"command": "/toolbox/kirocrew/0.7.0.8/bin/kirocrew", "args": [name]},
    )
    before = rewriter._rewrite_inputs_fingerprint(**kwargs)
    monkeypatch.setattr(
        agent_mod,
        "managed_mcp_spec_entry",
        lambda name, **_kw: {"command": "/toolbox/kirocrew/0.7.0.9/bin/kirocrew", "args": [name]},
    )
    after = rewriter._rewrite_inputs_fingerprint(**kwargs)

    assert before["managed_control_plane"] == {
        "kirocrew-core": ["/toolbox/kirocrew/0.7.0.8/bin/kirocrew", ["kirocrew-core"]],
        "kirocrew-cron": ["/toolbox/kirocrew/0.7.0.8/bin/kirocrew", ["kirocrew-cron"]],
    }
    assert before != after
    assert {k for k in before if before[k] != after[k]} == {"managed_control_plane"}
    assert rewriter._FINGERPRINT_SCHEMA >= 9


# --- The denial reason reaches the session --------------------------------------
#
# Diagnosis on the ticket took three wrong turns because the one accurate line
# ("spawned X is not the spec's Y") lived only in the daemon's stdout. It now
# rides on the frames forwarded to the denied backend and is quoted by that
# backend's ``identity_unattested`` refusal.


def test_the_gate_reports_why_it_denied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    launcher = tmp_path / "kirocrew"
    launcher.write_text("#!/bin/sh\n")
    other = tmp_path / "toolbox-exec"
    other.write_text("#!/bin/sh\n")
    monkeypatch.setattr(
        agent_mod,
        "managed_mcp_spec_entry",
        lambda name, **_kw: {"command": str(launcher), "args": ["mcp-core"]},
    )
    from kiro_crew.mcp_gateway import gatewayd as gw

    denial: list[str] = []
    assert not gw._spawns_own_control_plane(
        "kirocrew-core", str(other), ["mcp-core"], env={}, denial=denial
    )
    assert denial == [f"spawned {str(other)!r} is not the spec's {str(launcher)!r}"]
    accepted: list[str] = []
    assert gw._spawns_own_control_plane(
        "kirocrew-core", str(launcher), ["mcp-core"], env={}, denial=accepted
    )
    assert accepted == []
    # A name outside the reserved set is not a denial and records nothing.
    quiet: list[str] = []
    assert not gw._spawns_own_control_plane("my-tool", str(other), [], env={}, denial=quiet)
    assert quiet == []


def test_a_denied_reserved_backend_is_told_why_and_never_handed_the_token() -> None:
    from types import SimpleNamespace

    from kiro_crew.mcp_caller import CallerContext
    from kiro_crew.mcp_gateway import gatewayd as gw

    base = CallerContext(session_key="dashboard:chat-69")
    conn = SimpleNamespace(stub_session_token="tok")
    reason = "spawned '/opt/local/bin/kirocrew' is not the spec's '/tb/kirocrew'"
    denied = SimpleNamespace(control_plane=False, control_plane_denial=reason)
    theirs = SimpleNamespace(control_plane=False, control_plane_denial="")
    ours = SimpleNamespace(control_plane=True, control_plane_denial="")

    handed = gw._caller_for_backend(denied, base, conn)  # type: ignore[arg-type]
    assert handed is not None and handed.identity_denial == reason
    assert handed.session_token == "", "a denial never comes with the token"
    assert base.identity_denial == "" and base.session_token == "", "base never mutated"
    assert gw._caller_for_backend(theirs, base, conn) is base  # type: ignore[arg-type]
    accepted = gw._caller_for_backend(ours, base, conn)  # type: ignore[arg-type]
    assert accepted is not None and accepted.session_token == "tok"
    assert accepted.identity_denial == ""


def test_the_denial_survives_the_meta_round_trip_and_is_absent_when_empty() -> None:
    from kiro_crew.mcp_caller import CALLER_META_KEY, CallerContext, build_caller_meta

    plain = build_caller_meta(CallerContext(session_key="k"))
    assert "identityDenial" not in plain[CALLER_META_KEY]
    reason = "child environment carries non-empty LD_PRELOAD"
    meta = build_caller_meta(CallerContext(session_key="k", identity_denial=reason))
    assert meta[CALLER_META_KEY]["identityDenial"] == reason
    parsed = CallerContext.from_meta(meta)
    assert parsed is not None and parsed.identity_denial == reason
    assert parsed.session_token == ""

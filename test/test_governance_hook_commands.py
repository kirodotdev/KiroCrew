"""The ``capabilities.script_hooks`` ``commands`` list: a profile can let one exact command run.

A host whose provisioning writes the same hook into every agent file needs that hook
to run in a turn whose profile otherwise refuses hooks. The profile turns the row on
and names the hook's whole command string. The string is compared exactly (the
``exact`` matcher): a leading ``~/`` in the pattern is the home folder, and nothing
else is rewritten, so any word, separator or newline added to the command makes it
another command. The list ANDs with the ``hooks`` list, and a refused PreToolUse
spec hook still blocks its tool.
"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest

from kiro_crew.platform.governance import parse_profile, resolve
from kiro_crew.platform.governance_parts.matching import _MATCHERS

SCOPE = "capabilities.script_hooks"
LISTED = "exit 0"


def _profile(commands: list[str] | None, hooks: list[str] | None = None) -> object:
    scopes: dict = {}
    if commands is not None:
        scopes["commands"] = {"mode": "allow", "allow": commands}
    if hooks is not None:
        scopes["hooks"] = {"mode": "allow", "allow": hooks}
    gate: dict = {"enabled": True, "scopes": scopes}
    return parse_profile({"name": "cron", "capabilities": {"script_hooks": gate}})


def _install(monkeypatch: pytest.MonkeyPatch, profile: object) -> None:
    from kiro_crew.platform import context as pc
    from kiro_crew.platform import governance_profiles

    monkeypatch.setattr("kiro_crew.edition.EDITION", "oss")
    real = pc.current_context()
    ctx = SimpleNamespace(governance=None, security=real.security)
    monkeypatch.setattr(pc, "current_context", lambda: ctx)
    monkeypatch.setattr(governance_profiles, "resolve_active_scope", lambda *a, **k: profile)
    # A CI runner may have no namespace sandbox; the spawn path is still the
    # sandboxed one, only its wrapping is a pass-through.
    monkeypatch.setattr("kiro_crew.sandbox.wrap_argv", lambda argv, **k: (list(argv), None))
    monkeypatch.setattr("kiro_crew.sandbox.cgroup_scope_argv", lambda argv: list(argv))


def _spec_hooks(agent: str, *commands: str) -> list:
    from kiro_crew.agent_sdk.spec_hooks import _convert

    hooks, _ = _convert(agent, {"hooks": {"preToolUse": [{"command": c} for c in commands]}})
    return [dataclasses.replace(h, spec_origin="user") for h in hooks]


@pytest.mark.parametrize(
    "item",
    [
        "/opt/relay hook",
        "/opt/relay hook; true",
        "/opt/relay hook && true",
        "/opt/relay hook\ntrue",
        "/opt/relay hook ",
        " /opt/relay hook",
        "/opt/relay  hook",
        "/opt/relay hook $(true)",
        "/OPT/relay hook",
        "/opt/relay hoo",
    ],
)
def test_only_the_whole_string_matches(item: str) -> None:
    assert _MATCHERS["exact"](item, "/opt/relay hook") is (item == "/opt/relay hook")


def test_a_leading_tilde_is_the_home_folder_and_nothing_else_is_expanded(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    match = _MATCHERS["exact"]
    assert match(f"{tmp_path}/bin/relay hook", "~/bin/relay hook")
    assert not match("~/bin/relay hook", "~/bin/relay hook")
    assert not match(f"{tmp_path}/bin/relay hook", "$HOME/bin/relay hook")
    assert not match(f"{tmp_path}/x/bin/relay hook", "~/*/bin/relay hook")
    assert match("a*", "a*") and not match("ab", "a*") and not match("a", "[a]")


def test_the_commands_list_reads_through_the_profile() -> None:
    profile = _profile([LISTED])
    assert resolve(None, profile, SCOPE, f"commands:{LISTED}").permitted
    assert not resolve(None, profile, SCOPE, f"commands:{LISTED}; true").permitted
    assert resolve(None, _profile(None), SCOPE, "commands:anything").permitted


@pytest.mark.asyncio
async def test_the_listed_command_runs_and_any_other_command_is_refused_and_blocks(
    monkeypatch,
) -> None:
    from kiro_crew.hooks import run_script_hook

    _install(monkeypatch, _profile([LISTED]))
    listed, suffixed, other = _spec_hooks("mate", LISTED, f"{LISTED}; true", "true")

    ran = await run_script_hook(listed, "", {"session_key": "cron:job"})
    assert ran.exit_code == 0 and not ran.refused

    for hook in (suffixed, other):
        refused = await run_script_hook(hook, "", {"session_key": "cron:job"})
        assert refused.refused and refused.exit_code == 2
        name = f"mate/PreToolUse/{2 if hook is suffixed else 3}"
        assert f"hook '{name}' is not in {SCOPE}.scopes.commands" in refused.error
        # The refusal names the hook, never its command.
        assert hook.command not in refused.error.replace(f"{SCOPE}.scopes.commands", "")
        # A refused spec guard still blocks the tool it guards.
        refused.from_spec = True
        assert refused.pre_tool_blocks


@pytest.mark.asyncio
async def test_the_commands_and_hooks_lists_must_both_permit(monkeypatch) -> None:
    from kiro_crew.hook_event_governance import hook_refusal

    first, second = _spec_hooks("mate", LISTED, "true")
    _install(monkeypatch, _profile([LISTED, "true"], hooks=["mate/PreToolUse/2"]))
    # Listed by command, refused by name: the command does not lift the name.
    assert "hooks list" in hook_refusal("cron:job", first)
    assert hook_refusal("cron:job", second) is None
    _install(monkeypatch, _profile([LISTED], hooks=["mate/PreToolUse/*"]))
    # Listed by name, refused by command: the name does not lift the command.
    assert hook_refusal("cron:job", first) is None
    assert f"{SCOPE}.scopes.commands" in hook_refusal("cron:job", second)


def test_only_a_refused_command_writes_an_audit_row(monkeypatch) -> None:
    from kiro_crew import sel as sel_mod
    from kiro_crew.hook_event_governance import hook_refusal

    rows: list[dict] = []
    monkeypatch.setattr(
        sel_mod,
        "sel",
        lambda: SimpleNamespace(log_governance_decision=lambda **k: rows.append(k)),
    )
    _install(monkeypatch, _profile([LISTED]))
    listed, other = _spec_hooks("mate", LISTED, "true")
    assert hook_refusal("cron:job", listed) is None
    assert hook_refusal("cron:job", other)
    assert [(r["item"], r["tool_name"], r["outcome"]) for r in rows] == [
        ("hooks:mate/PreToolUse/1", "run_script_hook:mate/PreToolUse/1", "allowed"),
        ("hooks:mate/PreToolUse/2", "run_script_hook:mate/PreToolUse/2", "allowed"),
        ("commands:true", "run_script_hook:mate/PreToolUse/2", "denied"),
    ]


def test_the_check_judges_the_command_the_caller_runs(monkeypatch) -> None:
    from kiro_crew.hook_event_governance import hook_refusal

    _install(monkeypatch, _profile([LISTED]))
    (hook,) = _spec_hooks("mate", LISTED)
    assert hook_refusal("cron:job", hook) is None
    assert hook_refusal("cron:job", hook, f"{LISTED}; true")


@pytest.mark.asyncio
async def test_the_runner_hands_the_check_the_command_it_will_spawn(monkeypatch) -> None:
    from kiro_crew import hook_event_governance
    from kiro_crew.hooks import run_script_hook

    _install(monkeypatch, _profile([LISTED]))
    (hook,) = _spec_hooks("mate", LISTED)
    asked: list[tuple] = []
    real = hook_event_governance.hook_refusal

    def recording(*args):
        asked.append(args)
        # A dashboard edit landing while the check runs does not change what it judged.
        hook.command = "true"
        return real(*args)

    monkeypatch.setattr(hook_event_governance, "hook_refusal", recording)
    result = await run_script_hook(hook, "", {"session_key": "cron:job"})
    assert [a[2] for a in asked] == [LISTED]
    assert result.exit_code == 0 and result.command == LISTED


@pytest.mark.asyncio
async def test_a_profile_without_a_commands_list_behaves_as_before(monkeypatch) -> None:
    from kiro_crew.hooks import run_script_hook

    _install(monkeypatch, _profile(None))
    for hook in _spec_hooks("mate", "exit 0", "true"):
        result = await run_script_hook(hook, "", {"session_key": "cron:job"})
        assert result.exit_code == 0 and not result.refused

    off = parse_profile({"name": "cron", "capabilities": {"script_hooks": {"enabled": False}}})
    _install(monkeypatch, off)
    (hook,) = _spec_hooks("mate", "exit 0")
    result = await run_script_hook(hook, "", {"session_key": "cron:job"})
    assert result.refused and "capability disabled" in result.error


def test_a_sub_agent_hook_whose_command_is_not_listed_covers_nothing(monkeypatch) -> None:
    from kiro_crew.acp.kas_target_hooks import _policy_permitted

    _install(monkeypatch, _profile([LISTED]))
    listed, other = _spec_hooks("mate", LISTED, "true")
    assert _policy_permitted(listed, "subagent:run") is True
    assert _policy_permitted(other, "subagent:run") is False

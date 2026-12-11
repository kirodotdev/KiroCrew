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
import os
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


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch) -> str:
    """The home folder the matcher reads, stubbed at its own seam: a plain path."""
    from kiro_crew.platform.governance_parts import matching

    folder = "/home/u-test"
    monkeypatch.setattr(matching, "_home", lambda: folder)
    return folder


def test_a_listed_tilde_command_meets_the_same_command_with_or_without_the_home_folder(
    home: str,
) -> None:
    match = _MATCHERS["exact"]
    expanded = home + "/bin/relay hook" if os.name != "nt" else home + "\\bin\\relay hook"
    # On POSIX the pattern's ~ is the home folder; on Windows nothing is expanded.
    assert match(expanded, "~/bin/relay hook") is (os.name != "nt")
    # The same spelling on both sides matches as written.
    assert match("~/bin/relay hook", "~/bin/relay hook")
    assert match("$HOME/bin/relay hook", "$HOME/bin/relay hook")
    # A hook written with ~ meets a list that names the home folder, where the
    # hook's shell reads ~ that way.
    assert match("~/bin/relay hook", expanded) is (os.name != "nt")


@pytest.mark.parametrize(
    "item",
    [
        "~user/bin/relay hook",
        "$HOME/bin/relay hook",
        "${HOME}/bin/relay hook",
        "%USERPROFILE%/bin/relay hook",
        "'~'/bin/relay hook",
        "~/bin/relay hook ",
        " ~/bin/relay hook",
        "~//bin/relay hook",
        "~/bin/relay hook; true",
        "~/x/bin/relay hook",
    ],
)
def test_only_the_shells_own_tilde_is_read_as_the_home_folder(home: str, item: str) -> None:
    assert not _MATCHERS["exact"](item, "~/bin/relay hook")


# The shape a host security agent's provisioning writes into every agent file:
# a path under the user's home and one argument.
PROVISIONED = "~/.tools/bin/security-relay kiro-cli"


def test_a_provisioned_hook_is_allowed_with_a_plain_home() -> None:
    from kiro_crew.platform.governance_parts.matching import _same_command

    written = "/home/u/.tools/bin/security-relay kiro-cli"
    assert _same_command(written, PROVISIONED, "/home/u", windows=False)
    assert _same_command(PROVISIONED, PROVISIONED, "/home/u", windows=False)
    assert not _same_command(written + "; true", PROVISIONED, "/home/u", windows=False)


@pytest.mark.parametrize("home", ["C:\\Users\\First Last", "C:\\Users\\a&b", "C:\\Users\\u"])
@pytest.mark.parametrize(
    ("listed", "hook"),
    [
        ("~\\bin\\relay.exe", "{home}\\bin\\relay.exe"),
        ("~/bin/relay", "{home}/bin/relay"),
        ("~/bin/relay", "{home}\\bin\\relay"),
        ("C:\\Users\\u\\bin\\relay x", "c:\\users\\u\\bin\\relay x"),
        ("C:\\Users\\u\\bin\\relay x", "C:/Users/u/bin/relay x"),
        ("tool\\sub --x", "tool/sub --x"),
        ('"C:\\a.exe \\x', '"C:\\a.exe /x'),
        (".\\copy", "copy"),
    ],
)
def test_on_windows_an_entry_matches_only_the_same_string(
    home: str, listed: str, hook: str
) -> None:
    from kiro_crew.platform.governance_parts.matching import _same_command

    assert not _same_command(hook.format(home=home), listed, home, windows=True)
    assert _same_command(listed, listed, home, windows=True)


@pytest.mark.parametrize(
    "home",
    ["/home/a b", "/home/a&b", "/srv/x;y", "/home/$u", "/home/a'b", '/home/a"b', "/home/a\tb"],
)
def test_on_posix_a_home_that_a_shell_would_split_is_never_put_into_the_entry(home: str) -> None:
    from kiro_crew.platform.governance_parts.matching import _same_command

    assert not _same_command(f"{home}/bin/relay", "~/bin/relay", home, windows=False)
    # The entry still matches itself, written the same way.
    assert _same_command("~/bin/relay", "~/bin/relay", home, windows=False)


@pytest.mark.parametrize("home", [None, "", "relative/dir", "/home/u/", "/"])
def test_only_a_plain_absolute_home_variable_is_read_for_tilde(
    monkeypatch: pytest.MonkeyPatch, home: "str | None"
) -> None:
    if home is None:
        monkeypatch.delenv("HOME", raising=False)
    else:
        monkeypatch.setenv("HOME", home)
    match = _MATCHERS["exact"]
    assert not match("~/ok.sh", "/home/u/ok.sh")
    assert not match("/home/u/ok.sh", "~/ok.sh")
    assert match("~/ok.sh", "~/ok.sh")
    assert not match("~/ok.sh ", "~/ok.sh")


def test_the_home_is_the_variable_itself_not_the_account_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.platform.governance_parts.matching import _home

    monkeypatch.delenv("HOME", raising=False)
    assert _home() == ""
    monkeypatch.setenv("HOME", "/home/u")
    assert _home() == "/home/u"


def test_the_reported_command_is_allowed_with_a_plain_home(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.platform.governance_parts.matching import _same_command

    written = "/home/u/.tools/bin/security-relay kiro-cli"
    assert _same_command(written, PROVISIONED, "/home/u", windows=False)
    monkeypatch.setenv("HOME", "/home/u")
    assert _MATCHERS["exact"](written, PROVISIONED) is (os.name != "nt")


def test_an_entry_left_as_written_is_named_once_in_the_log(caplog) -> None:
    from kiro_crew.platform.governance_parts.matching import _same_command, _warn_unexpanded

    _warn_unexpanded.cache_clear()
    with caplog.at_level("WARNING", logger="kiro_crew.platform.governance"):
        for _ in range(3):
            _same_command("/home/a b/bin/relay", "~/bin/relay", "/home/a b", windows=False)
    lines = [r.getMessage() for r in caplog.records if "commands entry" in r.getMessage()]
    assert len(lines) == 1 and "'~/bin/relay'" in lines[0] and "a b" not in lines[0]


@pytest.mark.parametrize(
    ("listed", "hook", "matches"),
    [
        ("~/bin/relay\t--url=a/b", "/home/u/bin/relay\t--url=a/b", True),
        ("~/bin/relay\t--url=~/b", "/home/u/bin/relay\t--url=/home/u/b", False),
        ("~/bin/relay --a", "~/bin/relay --a", True),
        ("/home/u/bin/relay --a", "~/bin/relay --a", True),
        ("~\\bin\\relay", "/home/u\\bin\\relay", False),
        ("~ --a", "/home/u --a", False),
        ('"~/bin/relay" --a', '"/home/u/bin/relay" --a', False),
        ("/home/u/bin/relay", "/home/u/bin//relay", False),
        ("~user/bin/relay", "/home/user/bin/relay", False),
    ],
)
def test_on_posix_only_a_bare_leading_tilde_is_the_home_folder(
    listed: str, hook: str, matches: bool
) -> None:
    from kiro_crew.platform.governance_parts.matching import _same_command

    assert _same_command(hook, listed, "/home/u", windows=False) is matches


def test_a_bare_tilde_word_is_the_home_folder_and_globs_are_plain(home: str) -> None:
    match = _MATCHERS["exact"]
    # Only ~/ is read as the home folder; a bare ~ word stays as written.
    assert not match(home, "~")
    assert not match(f"{home} hook", "~ hook")
    assert not match("~ hook", f"{home} hook")
    assert not match(home + "/x/bin/relay hook", "~/*/bin/relay hook")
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


def test_each_command_decision_is_audited_by_the_hook_never_by_its_command(monkeypatch) -> None:
    from kiro_crew import sel as sel_mod
    from kiro_crew.hook_event_governance import hook_refusal

    rows: list[dict] = []
    monkeypatch.setattr(
        sel_mod,
        "sel",
        lambda: SimpleNamespace(log_governance_decision=lambda **k: rows.append(k)),
    )
    secret = "relay --token=s3cr3t-value"
    _install(monkeypatch, _profile([secret]))
    listed, other = _spec_hooks("mate", secret, "true --token=0th3r-value")
    assert hook_refusal("cron:job", listed) is None
    assert hook_refusal("cron:job", other)
    commands = [r for r in rows if r["item"].startswith("commands:")]
    assert [(r["item"], r["tool_name"], r["outcome"]) for r in commands] == [
        ("commands:mate/PreToolUse/1", "run_script_hook:mate/PreToolUse/1", "allowed"),
        ("commands:mate/PreToolUse/2", "run_script_hook:mate/PreToolUse/2", "denied"),
    ]
    for row in commands:
        assert row["scope"] == SCOPE and row["rule"] and row["layer"], row
        assert "PreToolUse" in row["reason"]
        assert "s3cr3t" not in repr(row) and "0th3r" not in repr(row), row


@pytest.mark.asyncio
async def test_a_skills_only_hook_is_not_judged_by_the_commands_list(monkeypatch, tmp_path) -> None:
    from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT, ScriptHookStore

    store = ScriptHookStore(tmp_path)
    store.create(
        {
            "name": "loader",
            "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
            "command": "",
            "skills": ["plain"],
        }
    )
    _install(monkeypatch, _profile([LISTED]))
    results = await store.fire(HOOK_EVENT_USER_PROMPT_SUBMIT, "hi", session_key="cron:job")
    assert [r.stdout for r in results] == ["Load skills: $plain"]


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"command": None},
        {"command": ""},
        {"command": "   "},
        {"command": "\t\n"},
    ],
    ids=["no-command-key", "command-null", "command-empty", "command-spaces", "command-blank"],
)
def test_a_hook_that_runs_no_command_asks_nothing_of_the_commands_list(
    monkeypatch, fields: dict
) -> None:
    from kiro_crew.hook_event_governance import hook_refusal, hook_refusal_without_audit
    from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT, ScriptHook

    _install(monkeypatch, _profile([LISTED]))
    hook = ScriptHook(
        id="loader1", name="loader", event=HOOK_EVENT_USER_PROMPT_SUBMIT, skills=["plain"], **fields
    )
    assert hook_refusal("cron:job", hook) is None
    assert hook_refusal_without_audit("cron:job", hook) is None


@pytest.mark.parametrize("command", ["\u00a0", "\u2003", " \u00a0 ", "\r", "\x0b", "\x0c"])
def test_a_command_of_characters_the_shell_runs_is_judged(monkeypatch, command: str) -> None:
    from kiro_crew.hook_event_governance import hook_refusal, hook_refusal_without_audit
    from kiro_crew.hooks import HOOK_EVENT_PRE_TOOL_USE, ScriptHook

    _install(monkeypatch, _profile([LISTED]))
    hook = ScriptHook(id="odd1", name="odd", event=HOOK_EVENT_PRE_TOOL_USE, command=command)
    assert f"{SCOPE}.scopes.commands" in hook_refusal("cron:job", hook)
    assert hook_refusal_without_audit("cron:job", hook)


def test_a_hook_with_a_command_and_skills_still_goes_through_the_list(monkeypatch) -> None:
    from kiro_crew.hook_event_governance import hook_refusal
    from kiro_crew.hooks import HOOK_EVENT_USER_PROMPT_SUBMIT, ScriptHook

    _install(monkeypatch, _profile([LISTED]))
    base = {"name": "loader", "event": HOOK_EVENT_USER_PROMPT_SUBMIT, "skills": ["plain"]}
    assert hook_refusal("cron:job", ScriptHook(id="a", command=LISTED, **base)) is None
    refused = hook_refusal("cron:job", ScriptHook(id="b", command="true", **base))
    assert refused and f"{SCOPE}.scopes.commands" in refused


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

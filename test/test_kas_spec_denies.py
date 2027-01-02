"""A KAS spec that pairs a grant with ``deniedCommands`` / write ``deniedPaths``
runs what the grant covers and no deny names, as on kiro-cli.

The projection records the grants those denies held back, with the denies
(``kas_spec_denies``); the gate refuses what a deny names (``spec-denies``) and
grants the rest only after the deny check clears it (``spec-builtin-grant``).
Anything Crew cannot read keeps asking.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from test_tool_call_classification_kas import _kas_builtin_flow

from kiro_crew.acp import kas_agents
from kiro_crew.acp._dispatch import attach_kas_custom_agents
from kiro_crew.acp.kas_permissions import CREW_ANSWERED_COMMANDS_KEY, CREW_SPEC_DENIES_KEY
from kiro_crew.acp.kas_spec_denies import projected_spec_denies
from kiro_crew.acp.types import AcpEvent
from kiro_crew.hooks import (
    TOOL_ALLOW,
    TOOL_AUTO_APPROVE,
    TOOL_DENY,
    HookManager,
    HooksConfig,
    hook_gate_kwargs,
)
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.testing.links import make_dir_link


@pytest.fixture(autouse=True)
def _no_profiles(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    yield
    gp.reset_store()
    ctx_mod.reset_context()


def _project(cwd: str = "", **spec: Any) -> tuple[dict[str, Any], Any]:
    out = kas_agents.to_client_custom_agent("a", {"name": "a", "prompt": "p", **spec}, "p")
    return out, projected_spec_denies([out], "a", cwd)


def _judge(event: AcpEvent, out: dict[str, Any], grant: Any):
    event.spec_granted_builtins = frozenset(out.get("_crewAnsweredBuiltins", ()))
    event.spec_granted_commands = tuple(out.get(CREW_ANSWERED_COMMANDS_KEY, ()))
    event.spec_denied_grant = grant
    return HookManager(HooksConfig()).on_tool_call(event.title, **hook_gate_kwargs(event))


def _shell(command: str) -> AcpEvent:
    return _kas_builtin_flow(
        "run_command", title="Run Command", kind="execute", raw_input={"command": command}
    )


def _write(path: Path | str) -> AcpEvent:
    return _kas_builtin_flow(
        "fs_write", title="Write", kind="edit", raw_input={"path": str(path), "content": "x"}
    )


_SHELL_SETTINGS = {
    "shell": {
        "allowedCommands": ["make build", "npm publish.*", "make clean.*"],
        "deniedCommands": ["npm publish.*", "make clean"],
    }
}


# ── shell ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("beside", [{}, {"autoAllowReadonly": True}], ids=["alone", "readonly"])
def test_an_allowed_command_no_deny_names_runs_without_a_prompt(beside) -> None:
    out, grant = _project(toolsSettings={"shell": {**_SHELL_SETTINGS["shell"], **beside}})
    assert CREW_ANSWERED_COMMANDS_KEY not in out, "only granted once the denies are checked"
    verdict = _judge(_shell("make build"), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")


@pytest.mark.parametrize(
    "command",
    ["npm publish --tag next", "make clean now"],
)
def test_an_allowed_command_a_deny_names_is_refused(command: str) -> None:
    """``make clean now``: a deny read as a prefix too, never narrower than kiro-cli."""
    out, grant = _project(toolsSettings=_SHELL_SETTINGS)
    verdict = _judge(_shell(command), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


@pytest.mark.parametrize("command", ["make cleanup", "make clean-all"])
def test_a_deny_is_never_a_hard_refusal_mid_word(command: str) -> None:
    """``make clean`` refuses ``make clean now``, never ``make cleanup``: the refusal
    reads a deny only up to a word end. The grant is still withheld, so it asks."""
    out, grant = _project(toolsSettings=_SHELL_SETTINGS)
    verdict = _judge(_shell(command), out, grant)
    assert verdict.tier != "spec-denies"
    assert verdict.action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    "command",
    ["npm test", "make build $(id)", "make build > out", "make build && npm publish x"],
)
def test_an_unmatched_or_unreadable_command_still_asks(command: str) -> None:
    out, grant = _project(toolsSettings=_SHELL_SETTINGS)
    verdict = _judge(_shell(command), out, grant)
    assert verdict.tier != "spec-builtin-grant"
    assert verdict.action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize("beside", [{}, {"autoAllowReadonly": True}], ids=["alone", "readonly"])
def test_an_allowed_tools_shell_grant_with_denies_runs_what_no_deny_names(beside) -> None:
    out, grant = _project(
        allowedTools=["shell"], toolsSettings={"shell": {"deniedCommands": ["rm .*"], **beside}}
    )
    assert (_judge(_shell("make build"), out, grant).tier) == "spec-builtin-grant"
    assert _judge(_shell("rm notes.txt"), out, grant).tier == "spec-denies"


@pytest.mark.parametrize(
    "denied",
    [["rm \\p{N}+"], [7], "rm .*", ["make clean|npm publish"], ["\\<git.*"]],
    ids=[
        "unreadable-entry",
        "not-a-string",
        "not-a-list",
        "top-level-alternation",
        "rust-word-boundary",
    ],
)
def test_a_deny_crew_cannot_read_keeps_the_grant_at_the_prompt(denied: Any) -> None:
    settings = {"shell": {"allowedCommands": ["make build"], "deniedCommands": denied}}
    out, grant = _project(toolsSettings=settings)
    assert grant is None
    assert _judge(_shell("make build"), out, grant).action == TOOL_ALLOW


def test_a_grouped_alternation_deny_is_checked_and_the_grant_answers_the_rest() -> None:
    """A ``|`` inside a group reads alike in Rust and here, so such a deny is read
    like any other: the grant beside it is answered and the deny refuses what it
    names. Only a top-level ``|`` (above) keeps the grant at the prompt."""
    settings = {
        "shell": {"allowedCommands": ["make .*"], "deniedCommands": ["make (clean|dist)( .*)?"]}
    }
    out, grant = _project(toolsSettings=settings)
    assert grant is not None and grant.denied_commands == ("make (clean|dist)( .*)?",)
    for command in ("make build", "make test"):
        verdict = _judge(_shell(command), out, grant)
        assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant"), command
    for command in ("make clean", "make dist now"):
        verdict = _judge(_shell(command), out, grant)
        assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies"), command


def test_a_deny_in_rust_syntax_is_checked_and_the_grant_answers_the_rest() -> None:
    """``\\d`` is read as Rust reads it on an all-ASCII command, so the deny is
    checked here and the grant beside it answered. A command with a non-ASCII
    character is one the ASCII reading cannot judge, so it is not granted."""
    settings = {
        "shell": {"allowedCommands": ["make build", "rm .*"], "deniedCommands": [r"rm \d+"]}
    }
    out, grant = _project(toolsSettings=settings)
    assert grant is not None
    assert _judge(_shell("make build"), out, grant).tier == "spec-builtin-grant"
    assert _judge(_shell("rm 42"), out, grant).tier == "spec-denies"
    assert _judge(_shell("rm notes"), out, grant).tier == "spec-builtin-grant"
    assert _judge(_shell("rm \u0663"), out, grant).action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize("order", [1, -1])
def test_an_ascii_read_deny_never_lifts_the_refusal_another_deny_makes(order: int) -> None:
    """``make \\w+`` cannot judge a non-ASCII command, but ``npm publish( .*)?`` beside
    it still names ``npm publish ./caf\u00e9``, so the gate refuses it, as kiro-cli does."""
    denied = [r"npm publish( .*)?", r"make \w+"][::order]
    settings = {"shell": {"allowedCommands": ["npm .*"], "deniedCommands": denied}}
    out, grant = _project(toolsSettings=settings)
    assert grant is not None
    verdict = _judge(_shell("npm publish ./caf\u00e9"), out, grant)
    assert (verdict.tier, verdict.action) == ("spec-denies", TOOL_DENY)
    assert _judge(_shell("npm test \u00e9"), out, grant).action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    "beside",
    [{"autoAllowReadonly": "yes"}],
)
def test_another_restriction_beside_the_deny_keeps_the_grant_at_the_prompt(beside) -> None:
    settings = {"shell": {"allowedCommands": ["make build"], "deniedCommands": ["rm .*"], **beside}}
    out, grant = _project(toolsSettings=settings)
    assert grant is None or not grant.commands


def test_a_grant_beside_denied_commands_and_deny_by_default_runs_what_no_deny_names() -> None:
    """``denyByDefault`` refuses only a command no ``allowedCommands`` entry matches,
    so beside a checked deny it holds no matched command back, as on kiro-cli: the
    deny lift answers it, and the deny still refuses what it names."""
    settings = {
        "shell": {
            "allowedCommands": ["make build", "rm .*"],
            "deniedCommands": ["rm .*"],
            "denyByDefault": True,
        }
    }
    out, grant = _project(toolsSettings=settings)
    assert CREW_ANSWERED_COMMANDS_KEY not in out
    assert grant is not None and grant.commands == ("make build", "rm .*")
    verdict = _judge(_shell("make build"), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")
    denied = _judge(_shell("rm notes"), out, grant)
    assert (denied.action, denied.tier) == (TOOL_DENY, "spec-denies")
    # Without the deny, the same `denyByDefault` keeps the grant.
    plain, plain_grant = _project(
        toolsSettings={"shell": {"allowedCommands": ["make build"], "denyByDefault": True}}
    )
    assert plain[CREW_ANSWERED_COMMANDS_KEY] == ["make build"]
    plain_verdict = _judge(_shell("make build"), plain, plain_grant)
    assert (plain_verdict.action, plain_verdict.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")
    # A whole-tool shell grant beside the same keys still asks.
    _, tool_grant = _project(allowedTools=["shell"], toolsSettings=settings)
    assert tool_grant is not None and "execute_bash" not in tool_grant.builtins


# ── a deny KAS did not carry, with no grant beside it ─────────────────────────

#: Entries KAS gets no rule for (no glob spelling), each one Crew reads itself.
_UNCARRIED = {"shell": {"deniedCommands": [r"docker\s+push.*", r"rm -rf \w+", "npm publish.*"]}}


@pytest.mark.parametrize(
    "command", ["docker push img:1", "docker  push", "rm -rf build", "npm publish ."]
)
def test_an_uncarried_deny_refuses_what_it_names_without_a_grant(command: str) -> None:
    """No grant beside the deny, so nothing is lifted; the record only refuses, and
    the auto-approve floor (a cron job with ``approval_mode: auto``) refuses too."""
    from kiro_crew import permission_floor

    out, grant = _project(toolsSettings=_UNCARRIED)
    assert grant is not None and not grant.builtins and not grant.commands
    assert grant.denied_commands == (r"docker\s+push.*", r"rm -rf \w+", "npm publish.*")
    event = _shell(command)
    verdict = _judge(event, out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")
    reason = permission_floor.refusal_for(event, session_key="cron:probe", security_only=False)
    assert reason == verdict.reason and "deniedCommands" in reason
    clear = _shell("docker build .")
    _judge(clear, out, grant)
    assert (
        permission_floor.refusal_for(clear, session_key="cron:probe", security_only=False) is None
    )


@pytest.mark.parametrize("command", ["docker build .", "rm notes.txt", "make build"])
def test_an_uncarried_deny_leaves_other_commands_as_they_were(command: str) -> None:
    out, grant = _project(toolsSettings=_UNCARRIED)
    verdict = _judge(_shell(command), out, grant)
    assert verdict.tier not in ("spec-denies", "spec-builtin-grant")
    assert verdict.action == TOOL_ALLOW


def test_a_deny_kas_carries_records_nothing() -> None:
    """``npm publish.*`` reaches KAS as a deny rule, so Crew adds no record."""
    out, grant = _project(toolsSettings={"shell": {"deniedCommands": ["npm publish.*"]}})
    assert CREW_SPEC_DENIES_KEY not in out and grant is None


#: A top-level alternation: outside what Crew reads as wide as kiro-cli, and with a
#: class in a branch it has no glob either, so KAS gets no rule for it.
_TOP_LEVEL = "curl .*|wget [a-z].*"


def test_an_unreadable_uncarried_deny_refuses_nothing_and_is_named() -> None:
    """A top-level alternation is outside what Crew reads as wide as kiro-cli and
    this one has no glob: it refuses nothing, as before, and the notice names it as
    not refused. The readable entry beside it still refuses, and is not named."""
    from kiro_crew.agent_sdk.spec_hooks import spec_keys_notice

    spec = {
        "toolsSettings": {"shell": {"deniedCommands": [_TOP_LEVEL, r"docker\s+push.*"]}},
    }
    out, grant = _project(**spec)
    assert grant is not None and grant.denied_commands == (r"docker\s+push.*",)
    assert _judge(_shell("curl x"), out, grant).tier != "spec-denies"
    assert _judge(_shell("docker push x"), out, grant).tier == "spec-denies"
    lost = kas_agents.spec_keys_without_carrier(
        {"name": "a", **spec}, translates_tools_settings=True
    )
    decoded = [json.loads(item)["deniedCommand"] for item in lost]
    assert {(item["entry"], item["conditional"]) for item in decoded} == {
        (_TOP_LEVEL, False),
        (r"docker\s+push.*", True),
    }
    notice = spec_keys_notice("a", lost)
    assert _TOP_LEVEL in notice and "is not refused" in notice
    assert "and any command line they match whole." in notice
    assert "Any other command runs without a refusal, such as one inside $(...)" in notice
    assert "a ( ) group under an entry that does not start with .*" in notice
    assert "docker" not in notice.split("have no effect")[0]


def test_a_grouped_alternation_uncarried_deny_refuses_what_it_names() -> None:
    """A ``|`` inside a group reads alike in Rust and here, so the entry is read,
    recorded and refuses what it names on every approval policy. The optional tail
    keeps KAS from carrying the first entry, so the notice names it as refused by
    the gate, never as having no effect; the second travels as its branch globs."""
    from kiro_crew.agent_sdk.spec_hooks import spec_keys_notice

    entry = "^.*tool (sub|subcommand) (merge|clone)( .*)?$"
    spec = {"toolsSettings": {"shell": {"deniedCommands": [entry, "^(echo|printf) y$"]}}}
    out, grant = _project(**spec)
    assert grant is not None and grant.denied_commands == (entry, "^(echo|printf) y$")
    for command in ("tool sub merge", "x tool subcommand clone --now", "echo y", "printf y"):
        verdict = _judge(_shell(command), out, grant)
        assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies"), command
    for command in ("tool sub status", "tool subcommands merge", "echo n"):
        assert _judge(_shell(command), out, grant).tier != "spec-denies", command
    lost = kas_agents.spec_keys_without_carrier(
        {"name": "a", **spec}, translates_tools_settings=True
    )
    decoded = [json.loads(item)["deniedCommand"] for item in lost]
    assert [(item["entry"], item["conditional"]) for item in decoded] == [(entry, True)]
    notice = spec_keys_notice("a", lost)
    assert "no effect" not in notice and "is not refused" not in notice
    assert "refuses a plain command they name" in notice


@pytest.mark.parametrize(
    "regex",
    [r"^.*>.*\.kiro/.*$", ".*>.*", ".*<.*", "cat <.*", r".*\x3e.*", r"curl .*\x7c *sh"],
)
def test_a_redirect_deny_refuses_nothing_and_is_named(regex: str) -> None:
    """The row judges a plain command and each command of a chain, never a redirect,
    so a deny aimed at a redirect could never refuse: it is not recorded, and the notice names it as not refused.
    So is one naming such a character by a ``\\x`` escape (``\\x3e``, ``\\x7c``).
    """
    from kiro_crew.acp.kas_spec_denies import uncarried_denied_commands
    from kiro_crew.agent_sdk.spec_hooks import spec_keys_notice

    spec = {"toolsSettings": {"execute_bash": {"deniedCommands": [regex]}}}
    assert uncarried_denied_commands(spec["toolsSettings"], None) == []
    lost = kas_agents.spec_keys_without_carrier(
        {"name": "a", **spec}, translates_tools_settings=True
    )
    assert len(lost) == 1
    item = json.loads(lost[0])["deniedCommand"]
    assert item["key"] == "toolsSettings.execute_bash.deniedCommands"
    assert item["entry"] == regex and item["conditional"] is False
    assert "is not refused" in spec_keys_notice("a", lost)


def test_an_uncarried_deny_keeps_a_grant_already_in_the_record() -> None:
    """A ``web_fetch.trusted`` grant recorded first stays when the shell deny joins."""
    settings = {
        "web_fetch": {"trusted": ["https://docs\\.example\\.com/.*"]},
        "shell": {"deniedCommands": [r"docker\s+push.*"]},
    }
    out, grant = _project(toolsSettings=settings)
    assert grant is not None and grant.denied_commands == (r"docker\s+push.*",)
    assert grant.web_fetch_trusted == ("https://docs\\.example\\.com/.*",)
    assert _judge(_shell("docker push x"), out, grant).tier == "spec-denies"


def test_a_carried_dollar_anchored_deny_is_not_named_beside_an_uncarried_one() -> None:
    """``git push.*$`` reaches KAS as ``git push*``; only the entry neither KAS nor
    the gate enforces may be named."""
    spec = {
        "toolsSettings": {"shell": {"deniedCommands": ["git push.*$", _TOP_LEVEL]}},
    }
    lost = kas_agents.spec_keys_without_carrier(
        {"name": "a", **spec}, translates_tools_settings=True
    )
    assert len(lost) == 1
    item = json.loads(lost[0])["deniedCommand"]
    assert item["key"] == "toolsSettings.shell.deniedCommands"
    assert item["entry"] == _TOP_LEVEL and item["conditional"] is False


def test_readable_entries_past_the_bound_are_named_as_not_refused() -> None:
    """The record keeps the first 1024; each readable entry after them is named."""
    denied = [rf"docker\s+push img{i}" for i in range(1026)]
    spec = {"toolsSettings": {"shell": {"deniedCommands": denied}}}
    _, grant = _project(**spec)
    assert grant is not None and len(grant.denied_commands) == 1024
    lost = kas_agents.spec_keys_without_carrier(
        {"name": "a", **spec}, translates_tools_settings=True
    )
    decoded = [json.loads(item)["deniedCommand"] for item in lost]
    past = [item for item in decoded if item["past_bound"]]
    assert [item["entry"] for item in past] == [rf"docker\s+push img{i}" for i in (1024, 1025)]
    assert all(not item["conditional"] for item in past)
    assert len(lost) == 1026


def test_denied_commands_under_a_non_shell_key_stays_named() -> None:
    """Only a shell key's ``deniedCommands`` is enforced here; any other stays lost."""
    spec = {"toolsSettings": {"write": {"deniedCommands": ["rm .*"]}}}
    lost = kas_agents.spec_keys_without_carrier(
        {"name": "a", **spec}, translates_tools_settings=True
    )
    assert "toolsSettings.write.deniedCommands" in lost


def test_a_readable_uncarried_deny_is_named_as_refused_by_the_gate() -> None:
    """The gate refuses what such an entry names, so the notice names it with what
    the gate does not judge, never as having no effect."""
    from kiro_crew.agent_sdk.spec_hooks import spec_keys_notice

    lost = kas_agents.spec_keys_without_carrier(
        {"name": "a", **{"toolsSettings": _UNCARRIED}}, translates_tools_settings=True
    )
    # `npm publish.*` reaches KAS as a rule, so only the other two are named.
    decoded = [json.loads(item)["deniedCommand"] for item in lost]
    assert sorted(item["entry"] for item in decoded) == sorted((r"docker\s+push.*", r"rm -rf \w+"))
    assert all(item["conditional"] for item in decoded)
    notice = spec_keys_notice("a", lost)
    assert "no effect" not in notice and "is not refused" not in notice
    assert "refuses a plain command they name, and each command of a plain chain" in notice
    assert "with a plain redirect (> out.log, 2>&1) taken off when the command holds no" in notice
    assert "and any command line they match whole." in notice
    # What still runs: a wrapped command a start-anchored entry does not match
    # whole, a non-ASCII command under an ASCII-read entry, an overlong or a costly one.
    for said in (
        "one inside $(...), a backtick or a ( ) group under an entry that does not start with .*",
        "one with a non-ASCII character under an entry using \\b, \\w, \\s, \\d or (?i)",
        "one over 4,096 characters, or one too costly to check.",
    ):
        assert said in notice, said


@pytest.mark.parametrize("entry", ["^(touch blocked|touch [a-z]+;.*)$", "x[;a]y"])
def test_an_entry_writing_a_separator_beside_a_plain_branch_is_named_as_not_refused(
    entry: str,
) -> None:
    """A branch or class member that writes a separator names a chain the gate
    judges one command at a time, so a plain branch or member beside it does not
    make the entry refusable: the gate does not refuse by it on its own, and the
    notice names it as not refused, as it names ``rm .*;.*``."""
    from kiro_crew.acp.kas_spec_denies import uncarried_denied_commands
    from kiro_crew.agent_sdk.spec_hooks import spec_keys_notice

    settings = {"shell": {"deniedCommands": [entry]}}
    assert uncarried_denied_commands(settings, None) == []
    lost = kas_agents.spec_keys_without_carrier(
        {"name": "a", "toolsSettings": settings}, translates_tools_settings=True
    )
    decoded = [json.loads(item)["deniedCommand"] for item in lost]
    assert [(item["entry"], item["conditional"]) for item in decoded] == [(entry, False)]
    notice = spec_keys_notice("a", lost)
    assert entry in notice and "is not refused" in notice


@pytest.mark.parametrize(
    ("command", "refused"),
    [
        ("cd app && docker push x", True),
        ("ls; docker push x", True),
        ("cd D:/app && docker push x", True),
        ("cd D:\\app && docker push x", False),
        ("cd café && docker push x", False),
        ("ls --% && docker push x", False),
        ("echo $(docker push x)", False),
        ("echo `docker push x`", False),
        ("docker push x > out", True),
        ("docker push x > 'out'", True),
        ("cd app\ndocker push x", False),
        ("docker push x &", True),
        ("docker\tpush x", True),
        ("(docker push x)", False),
    ],
)
def test_an_uncarried_deny_refuses_each_command_of_a_chain_and_a_whole_line_it_matches(
    command: str, refused: bool
) -> None:
    """What the notice says, measured at the gate: with the uncarried record and no
    grant, a chain is refused piece by piece, its plain redirects taken off, and a
    command the splitter does not read is refused when an entry matches its whole
    line (``docker\\s+push.*`` matches ``docker\\tpush x``). One wrapped in a
    substitution or a group under these start-anchored entries is not."""
    out, grant = _project(toolsSettings=_UNCARRIED)
    tier = _judge(_shell(command), out, grant).tier
    assert (tier == "spec-denies") is refused


@pytest.mark.parametrize(
    "entry",
    [
        r"^docker\s+push.*$",
        r"\Adocker\s+push.*\z",
        r"^docker\x20push.*$",
        r"^docker[ \t\n]+push.*$",
    ],
)
def test_an_anchored_uncarried_deny_is_recorded_and_refuses(entry: str) -> None:
    """kiro-cli anchors every entry itself, so an explicit anchor is no redirect or
    separator: the entry is recorded and refuses what it names."""
    out, grant = _project(toolsSettings={"shell": {"deniedCommands": [entry]}})
    assert grant is not None and grant.denied_commands == (entry,)
    assert _judge(_shell("docker push x"), out, grant).tier == "spec-denies"


# ── write paths ───────────────────────────────────────────────────────────────


def _write_spec(tmp_path: Path, **extra: Any) -> dict[str, Any]:
    return {
        "allowedTools": ["write"],
        "toolsSettings": {
            "write": {
                "allowedPaths": [f"{tmp_path}/autopilot/**"],
                "deniedPaths": [f"{tmp_path}/autopilot/secret"],
            }
        },
        **extra,
    }


def test_an_allowed_write_no_deny_covers_runs_without_a_prompt(tmp_path: Path) -> None:
    (tmp_path / "autopilot").mkdir()
    out, grant = _project(str(tmp_path), **_write_spec(tmp_path))
    verdict = _judge(_write(tmp_path / "autopilot" / "run-report.md"), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")


def test_a_write_a_deny_covers_is_refused(tmp_path: Path) -> None:
    (tmp_path / "autopilot" / "secret").mkdir(parents=True)
    out, grant = _project(str(tmp_path), **_write_spec(tmp_path))
    verdict = _judge(_write(tmp_path / "autopilot" / "secret" / "key.txt"), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


def test_a_write_through_a_link_into_a_denied_dir_is_refused(tmp_path: Path) -> None:
    (tmp_path / "autopilot" / "secret").mkdir(parents=True)
    make_dir_link(tmp_path / "autopilot" / "door", tmp_path / "autopilot" / "secret")
    out, grant = _project(str(tmp_path), **_write_spec(tmp_path))
    verdict = _judge(_write(tmp_path / "autopilot" / "door" / "key.txt"), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


def test_an_ungranted_write_still_asks(tmp_path: Path) -> None:
    (tmp_path / "autopilot").mkdir()
    spec = _write_spec(tmp_path)
    spec["allowedTools"] = ["read"]
    out, grant = _project(str(tmp_path), **spec)
    verdict = _judge(_write(tmp_path / "autopilot" / "run-report.md"), out, grant)
    assert verdict.action == TOOL_ALLOW


def test_two_spellings_of_one_deny_still_grant(tmp_path: Path) -> None:
    """``secret/**`` and ``./secret/**`` anchor to one glob: both entries check, so
    the grant holds and the write they name is refused."""
    (tmp_path / "secret").mkdir()
    spec = _write_spec(tmp_path)
    spec["toolsSettings"]["write"]["allowedPaths"] = [f"{tmp_path}/**"]
    spec["toolsSettings"]["write"]["deniedPaths"] = ["secret/**", "./secret/**"]
    out, grant = _project(str(tmp_path), **spec)
    assert grant is not None and len(grant.denied_write_paths) == 1
    assert _judge(_write(tmp_path / "secret" / "k"), out, grant).tier == "spec-denies"


def test_only_the_alias_kiro_cli_keeps_is_read() -> None:
    """With both shell spellings set, kiro-cli keeps one; a deny under the other is
    not one it enforces, so the gate does not refuse on it either."""
    from kiro_crew.platform.tools_settings_aliases import canonical_tools_settings

    settings = {
        "shell": {"deniedCommands": ["rm .*"]},
        "execute_bash": {"deniedCommands": ["make build"]},
    }
    kept, dropped = canonical_tools_settings(settings)
    assert len(dropped) == 1
    out, grant = _project(allowedTools=["shell"], toolsSettings=settings)
    assert grant is not None
    kept_key = next(k for k in ("shell", "execute_bash") if k in kept)
    assert list(grant.denied_commands) == kept[kept_key]["deniedCommands"]


@pytest.mark.skipif(
    sys.platform == "win32", reason="Windows strips a trailing space from a directory name"
)
def test_a_blank_looking_deny_still_refuses_what_it_names(tmp_path: Path) -> None:
    """``" "`` is a real relative path to kiro-cli; it is kept and checked, never
    dropped, so the write it covers is refused rather than granted."""
    (tmp_path / " ").mkdir()
    spec = _write_spec(tmp_path)
    spec["toolsSettings"]["write"]["allowedPaths"] = [f"{tmp_path}/**"]
    spec["toolsSettings"]["write"]["deniedPaths"] = [" ", "protected"]
    out, grant = _project(str(tmp_path), **spec)
    assert grant is not None
    assert _judge(_write(tmp_path / " " / "k"), out, grant).tier == "spec-denies"


def test_an_empty_deny_entry_keeps_the_grant_at_the_prompt(tmp_path: Path) -> None:
    spec = _write_spec(tmp_path)
    spec["toolsSettings"]["write"]["deniedPaths"] = ["", "protected"]
    _, grant = _project(str(tmp_path), **spec)
    assert grant is None


def test_a_relative_deny_with_no_session_directory_grants_nothing(tmp_path: Path) -> None:
    spec = _write_spec(tmp_path)
    spec["toolsSettings"]["write"]["deniedPaths"] = ["secret/**"]
    out, grant = _project("", **spec)
    assert grant is None


@pytest.mark.parametrize(
    "target",
    ["autopilot/secret/key.txt", "slow/x", "gone/x"],
    ids=["another-deny-stalls", "target-stalls", "target-gives-no-form"],
)
def test_a_write_a_deny_covers_is_refused_while_a_lookup_stalls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    """A stalled link lookup, or one that gives no form, leaves unknown only a write no
    spelling already in hand is denied by."""
    from kiro_crew import security
    from kiro_crew.platform import spec_denied_gate

    slow, gone = tmp_path / "slow", tmp_path / "gone"

    def stalls_under_slow(path: str, **_kwargs: bool) -> set[str]:
        if Path(path) == slow or slow in Path(path).parents:
            raise security.PathResolutionStalled(path, str(slow))
        return set() if gone in Path(path).parents else {path}

    (tmp_path / "autopilot" / "secret").mkdir(parents=True)
    spec = _write_spec(tmp_path)
    spec["toolsSettings"]["write"]["deniedPaths"] += [f"{tmp_path}/slow/**", f"{tmp_path}/gone/**"]
    _, grant = _project(str(tmp_path), **spec)
    assert grant is not None
    denies, cwd = grant.denied_write_paths, str(tmp_path)
    monkeypatch.setattr(security, "_resolved_forms_bounded", stalls_under_slow)
    assert spec_denied_gate._path_denied(str(tmp_path / target), denies, cwd) is True
    open_target = str(tmp_path / "autopilot" / "run-report.md")
    assert spec_denied_gate._path_denied(open_target, denies, cwd) is None


_windows_only = pytest.mark.skipif(
    sys.platform != "win32", reason="the Windows spelling folds are identity off Windows"
)


def _alias(prefix: str, path: Path) -> str:
    """*path* spelled with a Windows local-drive alias *prefix* (``//?/`` with ``/``)."""
    return prefix + (str(path).replace("\\", "/") if prefix == "//?/" else str(path))


@_windows_only
@pytest.mark.parametrize("prefix", ["\\\\?\\", "\\\\.\\", "//?/"])
def test_an_alias_of_a_write_a_deny_covers_is_refused_on_windows(
    tmp_path: Path, prefix: str
) -> None:
    """``\\\\?\\C:\\...``, ``\\\\.\\C:\\...`` and ``//?/C:/...`` open the plain file, so
    a deny that covers the plain spelling refuses each of them."""
    (tmp_path / "autopilot" / "secret").mkdir(parents=True)
    out, grant = _project(str(tmp_path), **_write_spec(tmp_path))
    target = _alias(prefix, tmp_path / "autopilot" / "secret" / "key.txt")
    verdict = _judge(_write(target), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


@_windows_only
def test_a_loopback_share_write_whose_parent_segment_lands_in_a_deny_is_refused_on_windows(
    tmp_path: Path,
) -> None:
    """``\\\\localhost\\C$\\...\\x\\..\\secret\\key.txt`` opens ``C:\\...\\secret\\key.txt``,
    so the deny that covers the drive spelling refuses it."""
    (tmp_path / "autopilot" / "secret").mkdir(parents=True)
    out, grant = _project(str(tmp_path), **_write_spec(tmp_path))
    path = str(tmp_path / "autopilot" / "x" / ".." / "secret" / "key.txt")
    target = "\\\\localhost\\" + path[0] + "$" + path[2:]
    verdict = _judge(_write(target), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


@_windows_only
def test_a_relative_write_under_a_loopback_share_cwd_in_a_deny_is_refused_on_windows(
    tmp_path: Path,
) -> None:
    """With the session directory spelled ``\\\\localhost\\C$\\...``, a relative write
    opens the drive file under it, so the deny that covers the drive spelling refuses it."""
    (tmp_path / "autopilot" / "secret").mkdir(parents=True)
    p = str(tmp_path)
    out, grant = _project("\\\\localhost\\" + p[0] + "$" + p[2:], **_write_spec(tmp_path))
    verdict = _judge(_write("autopilot\\secret\\key.txt"), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


@_windows_only
@pytest.mark.parametrize(
    ("target", "deny", "drive"),
    [
        (
            "\\\\.\\C:\\..\\UNC\\fileserver\\Public\\report.txt",
            "C:/UNC/**",
            "C:\\UNC\\fileserver\\Public\\report.txt",
        ),
        (
            "//?/UNC/localhost/C$/../../fileserver/Public/report.txt",
            "C:/fileserver/**",
            "C:\\fileserver\\Public\\report.txt",
        ),
        (
            "//?/UNC/localhost/C$/../../fileserver/Public/report.txt.",
            "C:/fileserver/**",
            "C:\\fileserver\\Public\\report.txt",
        ),
    ],
    ids=["drive-climb", "share-climb", "share-climb-dot"],
)
def test_a_device_climb_onto_a_remote_share_is_not_refused_by_a_drive_deny_on_windows(
    tmp_path: Path, target: str, deny: str, drive: str
) -> None:
    """Win32 applies a device form's ``..`` below ``\\\\.\\`` or ``//?/``, so each target
    opens the remote share ``\\\\fileserver\\Public``; a deny on a ``C:`` folder of that
    name does not refuse it."""
    from kiro_crew.platform import spec_denied_gate

    spec = _write_spec(tmp_path)
    spec["toolsSettings"]["write"]["deniedPaths"].append(deny)
    _, grant = _project(str(tmp_path), **spec)
    assert grant is not None
    denies, cwd = grant.denied_write_paths, str(tmp_path)
    assert spec_denied_gate._path_denied(target, denies, cwd) is not True
    assert spec_denied_gate._path_denied(drive, denies, cwd) is True


@_windows_only
@pytest.mark.parametrize(
    "target",
    [
        lambda t: "\\\\?\\" + str(t / "autopilot" / "run-report.md"),
        lambda t: "\\\\?\\" + str(t / "autopilot" / "secret" / "key.txt."),
        lambda t: "\\\\?\\UNC\\server\\share\\autopilot\\secret\\key.txt",
    ],
    ids=["no-deny-covers-it", "trailing-dot", "verbatim-unc"],
)
def test_an_alias_whose_plain_spelling_no_deny_covers_is_not_refused_or_granted_on_windows(
    tmp_path: Path, target: Any
) -> None:
    """An alias whose plain spelling no deny covers, a name only the verbatim spelling
    reaches, and a UNC target are not refused by the deny, and the grant does not
    answer them either."""
    (tmp_path / "autopilot" / "secret").mkdir(parents=True)
    out, grant = _project(str(tmp_path), **_write_spec(tmp_path))
    verdict = _judge(_write(target(tmp_path)), out, grant)
    assert verdict.tier != "spec-denies" and verdict.action != TOOL_AUTO_APPROVE


def _missing_file_spec(tmp_path: Path) -> dict[str, Any]:
    """:func:`_write_spec` plus a deny on ``autopilot/hook.ps1``, a file not made yet."""
    spec = _write_spec(tmp_path)
    spec["toolsSettings"]["write"]["deniedPaths"].append(f"{tmp_path}/autopilot/hook.ps1")
    return spec


@_windows_only
@pytest.mark.parametrize(
    "target",
    [
        lambda t: str(t / "autopilot" / "hook.ps1") + ".",
        lambda t: str(t / "autopilot" / "hook.ps1") + " ",
        lambda t: str(t / "autopilot" / "hook.ps1") + ". ",
        lambda t: str(t / "autopilot" / "secret") + ".\\key.txt",
        lambda t: "\\\\.\\" + str(t / "autopilot" / "hook.ps1") + ".",
        lambda t: str(t / "autopilot" / "...") + "\\..\\hook.ps1.",
    ],
    ids=["dot", "space", "dot-space", "folder-dot", "device-alias-dot", "parent-after-dots"],
)
def test_a_missing_denied_name_spelled_with_a_trailing_dot_or_space_is_refused_on_windows(
    tmp_path: Path, target: Any
) -> None:
    """Win32 drops a name's trailing dots and spaces when it opens the path, so the
    write lands on the denied name, which does not exist yet, and the deny refuses it."""
    (tmp_path / "autopilot").mkdir()
    out, grant = _project(str(tmp_path), **_missing_file_spec(tmp_path))
    verdict = _judge(_write(target(tmp_path)), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


@_windows_only
def test_a_trailing_dot_on_a_name_no_deny_covers_keeps_the_grant_on_windows(
    tmp_path: Path,
) -> None:
    (tmp_path / "autopilot").mkdir()
    out, grant = _project(str(tmp_path), **_missing_file_spec(tmp_path))
    verdict = _judge(_write(str(tmp_path / "autopilot" / "run-report.md") + "."), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_AUTO_APPROVE, "spec-builtin-grant")


@_windows_only
def test_a_trailing_dot_name_under_a_session_folder_ending_in_a_space_is_refused_on_windows(
    tmp_path: Path,
) -> None:
    """A relative ``secret.\\key.txt`` is judged as ``secret\\key.txt`` under the session
    folder as written, so a deny anchored at ``proj \\w`` refuses it though neither exists."""
    cwd = str(tmp_path) + "\\proj \\w"
    spec = _write_spec(tmp_path)
    spec["toolsSettings"]["write"]["allowedPaths"] = [f"{cwd}/**"]
    spec["toolsSettings"]["write"]["deniedPaths"] = ["secret/**"]
    out, grant = _project(cwd, **spec)
    assert grant is not None and grant.denied_write_paths[0].endswith("/proj /w/secret/**")
    verdict = _judge(_write("secret.\\key.txt"), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


@_windows_only
def test_a_drive_relative_write_with_dots_after_the_drive_is_refused_without_a_cwd_on_windows(
    tmp_path: Path,
) -> None:
    """``C:..\\x`` is judged with the dots after the drive dropped, as ``C:\\x``, so a deny
    on that folder refuses it when the session has no directory to join it under."""
    (tmp_path / "autopilot" / "secret").mkdir(parents=True)
    out, grant = _project("", **_write_spec(tmp_path))
    assert grant is not None
    path = str(tmp_path / "autopilot" / "secret" / "key.txt")
    verdict = _judge(_write(path[0] + ":.." + path[2:]), out, grant)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


_STREAMS = "::$DATA" * 30
_DOT_STREAMS = ". ::$DATA" * 30 + ". "


@_windows_only
@pytest.mark.parametrize(
    ("suffix", "relative", "slashes"),
    [
        (_STREAMS, False, "\\"),
        (_DOT_STREAMS, False, "\\"),
        (_DOT_STREAMS, True, "\\"),
        (_STREAMS, False, "/"),
    ],
    ids=["stream", "dot-stream", "relative-dot-stream", "slash-stream"],
)
def test_a_write_with_thirty_stream_suffixes_is_judged_in_a_few_dozen_steps_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str, relative: bool, slashes: str
) -> None:
    """Each spelling of a write is judged once, so a name with thirty ``::$DATA``
    suffixes takes a few deny checks per suffix, not one per combination of them."""
    from kiro_crew.platform import spec_denied_gate

    judge = spec_denied_gate._path_denied
    calls = 0

    def counted(*args: Any) -> bool | None:
        nonlocal calls
        calls += 1
        assert calls <= 100, "a spelling of the write is judged more than once"
        return judge(*args)

    monkeypatch.setattr(spec_denied_gate, "_path_denied", counted)
    (tmp_path / "autopilot").mkdir()
    cwd = str(tmp_path / "autopilot")
    _, grant = _project("", **_write_spec(tmp_path))
    assert grant is not None
    path = ("" if relative else cwd + "\\") + "run-report.md" + suffix
    patterns = grant.denied_write_paths
    answer = spec_denied_gate._path_denied(path.replace("\\", slashes), patterns, cwd)
    assert answer is not True
    assert 1 < calls <= 100  # the recursion goes through the count


# ── plumbing ──────────────────────────────────────────────────────────────────


def test_the_record_never_reaches_the_wire() -> None:
    out, _ = _project(toolsSettings=_SHELL_SETTINGS)
    assert CREW_SPEC_DENIES_KEY in out
    params: dict[str, Any] = {}
    attach_kas_custom_agents(params, [out])
    (wire,) = params["_meta"]["kiro"]["customAgents"]
    assert CREW_SPEC_DENIES_KEY not in wire


def test_a_malformed_record_grants_nothing() -> None:
    out, _ = _project(toolsSettings=_SHELL_SETTINGS)
    out[CREW_SPEC_DENIES_KEY]["deniedCommands"] = "npm publish.*"
    assert projected_spec_denies([out], "a", "") is None


@_windows_only
def test_a_write_that_resolves_into_a_denied_mapped_share_is_refused_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deny on a mapped drive folder resolves to its share (``\\\\srv\\share``); a write
    whose target resolves into that share through a link elsewhere is refused."""
    from kiro_crew import security
    from kiro_crew.platform import spec_denied_gate

    link, share = "C:\\work\\link\\x.txt", "\\\\srv\\share\\secret"
    reals = {"z:/share/secret": {share}, link: {share + "\\x.txt"}}

    def resolve(path: str, **_kwargs: bool) -> set[str]:
        return reals.get(path, {path})

    spec = _write_spec(tmp_path)
    spec["toolsSettings"]["write"]["deniedPaths"].append("Z:/share/secret/**")
    _, grant = _project(str(tmp_path), **spec)
    assert grant is not None
    monkeypatch.setattr(security, "_resolved_forms_bounded", resolve)
    assert spec_denied_gate._path_denied(link, grant.denied_write_paths, str(tmp_path)) is True
    other = "C:\\work\\other\\x.txt"
    assert spec_denied_gate._path_denied(other, grant.denied_write_paths, str(tmp_path)) is False

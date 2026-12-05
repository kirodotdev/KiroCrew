"""The KAS ``spec-denies`` row judges each command of a chain.

A command's plain redirects are taken off first (``allowed_commands.split_redirects``),
then a chain ``allowed_commands.chain_commands`` splits is refused when a recorded
``deniedCommands`` entry names any one of its commands. A command it cannot split
(a substitution, a quote in a chain, a redirect it cannot read) is not refused by
this row, and still gets no grant, so it asks.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from test_tool_call_classification_kas import _kas_builtin_flow

from kiro_crew.acp import kas_agents
from kiro_crew.acp.kas_permissions import CREW_ANSWERED_COMMANDS_KEY
from kiro_crew.acp.kas_spec_denies import projected_spec_denies
from kiro_crew.acp.types import AcpEvent
from kiro_crew.hooks import TOOL_AUTO_APPROVE, TOOL_DENY, HookManager, HooksConfig, hook_gate_kwargs
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.spec_denied_gate import shell_denies_match


@pytest.fixture(autouse=True)
def _no_profiles(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    yield
    gp.reset_store()
    ctx_mod.reset_context()


_SETTINGS = {
    "shell": {
        "allowedCommands": ["make build", "docker\\s+push.*", "make clean.*"],
        "deniedCommands": ["docker\\s+push.*", "make clean"],
    }
}


def _judge(command: str):
    out = kas_agents.to_client_custom_agent(
        "a", {"name": "a", "prompt": "p", "toolsSettings": _SETTINGS}, "p"
    )
    event: AcpEvent = _kas_builtin_flow(
        "run_command", title="Run Command", kind="execute", raw_input={"command": command}
    )
    event.spec_granted_builtins = frozenset(out.get("_crewAnsweredBuiltins", ()))
    event.spec_granted_commands = tuple(out.get(CREW_ANSWERED_COMMANDS_KEY, ()))
    event.spec_denied_grant = projected_spec_denies([out], "a", "")
    return HookManager(HooksConfig()).on_tool_call(event.title, **hook_gate_kwargs(event))


@pytest.mark.parametrize(
    "command",
    [
        "docker push x && true",
        "true; docker push x",
        "make build | make clean now",
        "make build || docker push x",
        "docker push x > out",
        "docker push x >/dev/null 2>&1",
        "make build > out && docker push x",
        "make clean > out.log 2>&1",
    ],
)
def test_a_chain_a_deny_names_one_command_of_is_refused(command: str) -> None:
    """A plain redirect changes neither the command a deny names nor the chain."""
    verdict = _judge(command)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


@pytest.mark.parametrize(
    "command",
    [
        "make build && make cleanup",
        "docker push $(cat tag)",
        "echo `docker push x`",
        "true && docker push 'x'",
        "echo ready # then; docker push x",
        "[[ -n a || docker push x ]]",
        "ls > out.log",
        'docker push x > "out"',
    ],
    ids=[
        "no-deny-names-a-command",
        "substitution",
        "backtick",
        "quoted-chain",
        "comment-holds-a-separator",
        "test-body-holds-a-separator",
        "redirect-no-deny",
        "quoted-redirect",
    ],
)
def test_a_chain_no_deny_names_or_crew_cannot_split_is_not_refused_here(command: str) -> None:
    """Not refused by this row, as before, and not granted by the recorded grant."""
    verdict = _judge(command)
    assert verdict.tier != "spec-denies"
    assert verdict.action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    ("patterns", "command", "expected"),
    [
        (("yes",), "yes", True),
        (("yes",), "yes > out.log 2>&1", True),
        (("yes",), "yes >out.log", True),
        (("yes",), "yes &> out.log", True),
        ((r"rm -rf \w+",), "rm -rf scratch >/dev/null && ls", True),
        (("yes",), "ls > out.log", False),
        (("yes",), "ls && yes > out.log", True),
        (("yes",), "yes > out.log | cat", True),
        (("yes",), "yes > 'out.log'", None),
        (("yes",), "yes > 2>> out.log", None),
        (("yes",), "yes > out.log\nls", None),
        (("yes",), "yes |", None),
    ],
)
def test_shell_denies_match_reads_plain_redirects(
    patterns: tuple[str, ...], command: str, expected: bool | None
) -> None:
    """The row's judgement, redirects taken off: a deny names the command that runs,
    a command beside no deny is a definite no-match, and a shape it cannot read is
    unknown."""
    assert shell_denies_match(patterns, command) is expected

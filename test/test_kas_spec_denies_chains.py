"""The KAS ``spec-denies`` row judges each command of a chain, and the whole line.

A chain ``allowed_commands.chain_commands`` splits is refused when a recorded
``deniedCommands`` entry names any one of its commands. The plain redirects the
grant check takes off (``allowed_commands.split_redirects``) come off first, so
``docker push x > out.log 2>&1`` is judged as ``docker push x``. Every command is
also read whole, each entry anchored at both ends as kiro-cli reads it, so a
command the row cannot split (a substitution, a quote in a chain, any other
redirect) is refused when an entry matches its whole line. One no entry matches
whole is not refused by this row, and still gets no grant, so it asks.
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
        "docker push x > out.log",
        "docker push x > out.log 2>&1",
        "make clean >/dev/null && ls",
        "docker push $(cat tag)",
        "docker push x > 'out.log'",
        "docker push 'x' > out.log",
    ],
    ids=[
        "and",
        "semicolon",
        "pipe",
        "or",
        "redirect",
        "redirect-and-duplication",
        "redirect-in-a-chain",
        "substitution",
        "quoted-redirect",
        "quote-beside-a-redirect",
    ],
)
def test_a_chain_a_deny_names_one_command_of_or_the_whole_line_is_refused(command: str) -> None:
    """``docker\\s+push.*`` matches the last three whole, as kiro-cli reads it, though
    the row cannot split them."""
    verdict = _judge(command)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")


@pytest.mark.parametrize(
    "command",
    [
        "make build && make cleanup",
        "make build > out.log",
        "(docker push x) > out.log",
        "echo `docker push x`",
        "true && docker push 'x'",
        "echo ready # then; docker push x",
        "[[ -n a || docker push x ]]",
    ],
    ids=[
        "no-deny-names-a-command",
        "no-deny-names-a-redirected-command",
        "group-before-a-redirect",
        "backtick",
        "quoted-chain",
        "comment-holds-a-separator",
        "test-body-holds-a-separator",
    ],
)
def test_a_chain_no_deny_names_or_crew_cannot_split_is_not_refused_here(command: str) -> None:
    """No entry matches these whole: each is anchored at its start, as kiro-cli
    anchors it, and the row never unwraps a group, a substitution or a chain it
    cannot split. Not refused by this row, and not granted by the recorded grant."""
    verdict = _judge(command)
    assert verdict.tier != "spec-denies"
    assert verdict.action != TOOL_AUTO_APPROVE


#: What the judge answers once the plain redirects are off: a match, or unknown.
#: A command a redirect came off is never a definite no-match, so a Bot worker's
#: conditional hold stays for it. Neither entry matches a whole line below that a
#: piece does not.
_DENIES = ("yes", "rm -rf .*")


@pytest.mark.parametrize(
    ("command", "answer"),
    [
        ("yes > out.log 2>&1", True),
        ("rm -rf scratch >/dev/null && ls", True),
        ("ls > out.log", None),
        ("ls > yes", None),
        ("ls 2>&1", None),
        ("ls", False),
        ("yes $(x)", None),
        ("(yes) > out.log", None),
        ("ls\nyes", None),
    ],
    ids=[
        "redirect-after-a-denied-command",
        "redirect-inside-a-chain",
        "redirect-after-a-command-no-deny-names",
        "the-file-a-redirect-opens-is-not-judged",
        "a-duplication-alone-is-never-a-no-match",
        "a-command-with-no-redirect-is-a-no-match",
        "substitution-stays-unknown",
        "group-stays-unknown",
        "newline-chain-stays-unknown",
    ],
)
def test_the_judge_takes_plain_redirects_off_and_nothing_else(
    command: str, answer: bool | None
) -> None:
    """Only the redirects ``split_redirects`` reads come off; what one opens is
    ``platform.redirect_floor``'s to judge, never a deny's."""
    assert shell_denies_match(_DENIES, command) is answer


@pytest.mark.parametrize(
    ("deny", "command"),
    [
        (".*touch [a-z]+.*", "mkdir folder > touch file"),
        (r".*touch\s+file.*", "mkdir folder > touch file"),
        ("ls [0-9].*", "ls 2>&1"),
        (".*touch.*", "cat < touch"),
    ],
    ids=["a-word-after-the-target", "the-target-itself", "a-duplication", "an-input-redirect"],
)
def test_a_deny_that_names_a_redirects_words_names_the_command(deny: str, command: str) -> None:
    """kiro-cli reads a deny against the whole line, redirect included, and so does
    the row: a deny that names words only a redirect holds names the command."""
    assert shell_denies_match((deny,), command) is True

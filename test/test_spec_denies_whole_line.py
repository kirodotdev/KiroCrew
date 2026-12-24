"""The KAS ``spec-denies`` row reads a recorded deny against the whole line too.

kiro-cli matches each ``shell.deniedCommands`` entry against the whole command
line, anchored at both ends (``\\A{entry}\\z``). An entry KAS gets no rule for is
enforced only by Kiro Crew's gate, which also reads each command of a plain chain
on its own; it now reads the whole line as kiro-cli does as well, so a command it
cannot split (a ``( )`` group, ``$( )``, a backtick, a ``{ }`` group) is refused
when an entry matches its whole line, on every approval mode. A reading it cannot
finish never clears a command, and ``.*`` never crosses a newline, as Rust's does
not.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_tool_call_classification_kas import _kas_builtin_flow

from kiro_crew import permission_floor, platform_compat
from kiro_crew.acp import kas_agents
from kiro_crew.acp.kas_permissions import CREW_ANSWERED_COMMANDS_KEY
from kiro_crew.acp.kas_spec_denies import projected_spec_denies
from kiro_crew.acp.types import AcpEvent
from kiro_crew.agent_sdk.kas_tool_view import (
    deny_sentences,
    unjudged_denies_for_command,
    worker_deny_records,
)
from kiro_crew.hooks import TOOL_AUTO_APPROVE, TOOL_DENY, HookManager, HooksConfig, hook_gate_kwargs
from kiro_crew.platform import allowed_commands
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.spec_denied_gate import shell_denies_match

#: The reported entry: ``\\b`` gives it no glob, so KAS gets no rule for it.
_REPRO = r".*\b(touch)\s+kc\S*rx\S*\.txt\b.*"

#: Shapes the gate's splitter does not read, each matched whole by :data:`_REPRO`.
_WRAPPED = [
    "(touch kc2rx.txt)",
    "$(touch kc2rx.txt)",
    "echo $(touch kc2rx.txt)",
    "echo `touch kc2rx.txt`",
    "{ touch kc2rx.txt; }",
]
_WRAPPED_IDS = ["group", "substitution", "inside-an-argument", "backtick", "brace-group"]

#: An entry KAS gets no rule for either, which names none of the commands below:
#: beside it, every entry of a spec is recorded for the gate.
_BESIDE = r"rm\s+-rf\s.*"


@pytest.fixture(autouse=True)
def _no_profiles(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", profiles)
    gp.reset_store()
    yield
    gp.reset_store()
    ctx_mod.reset_context()


def _shell(command: str) -> AcpEvent:
    return _kas_builtin_flow(
        "run_command", title="Run Command", kind="execute", raw_input={"command": command}
    )


def _stamped(command: str, denied: list[str], **spec: Any) -> AcpEvent:
    """*command* as a KAS shell request of an agent whose spec denies *denied*."""
    settings = {"shell": {"deniedCommands": denied}}
    out = kas_agents.to_client_custom_agent(
        "a", {"name": "a", "prompt": "p", "toolsSettings": settings, **spec}, "p"
    )
    event = _shell(command)
    event.spec_granted_builtins = frozenset(out.get("_crewAnsweredBuiltins", ()))
    event.spec_granted_commands = tuple(out.get(CREW_ANSWERED_COMMANDS_KEY, ()))
    event.spec_denied_grant = projected_spec_denies([out], "a", "")
    assert event.spec_denied_grant is not None
    return event


def _judge(event: AcpEvent, *, trusted: bool = False):
    config = HooksConfig(auto_approve_tools=["*"]) if trusted else HooksConfig()
    return HookManager(config).on_tool_call(event.title, **hook_gate_kwargs(event))


def _conditional(entry: str) -> tuple[Any, ...]:
    """A Bot worker's record of *entry*, a gate-only deny."""
    item = {
        "key": "shell.deniedCommands",
        "entry": entry,
        "conditional": True,
        "past_bound": False,
        "whole": False,
    }
    return worker_deny_records([item])


@pytest.mark.parametrize("command", _WRAPPED, ids=_WRAPPED_IDS)
def test_a_wrapped_command_the_entry_matches_whole_is_refused_on_every_mode(command: str) -> None:
    """Refused as kiro-cli refuses it: at the prompt, under Trust, and by the floor
    an auto-approving cron job runs through."""
    assert shell_denies_match((_REPRO,), command) is True
    event = _stamped(command, [_REPRO])
    for trusted in (False, True):
        verdict = _judge(event, trusted=trusted)
        assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-denies")
    reason = permission_floor.refusal_for(event, session_key="cron:probe", security_only=False)
    assert reason is not None and "deniedCommands" in reason


@pytest.mark.parametrize("command", _WRAPPED, ids=_WRAPPED_IDS)
def test_a_native_sub_agent_is_refused_a_wrapped_command_its_parents_entry_matches(
    command: str,
) -> None:
    """The ``spec-parent-limits`` row runs the same judge on the parent's record."""
    from kiro_crew.hooks import SpecDeniedGrant, SpecParentLimits

    event = _shell(command)
    denies = SpecDeniedGrant(denied_commands=(_REPRO,))
    event.spec_parent_limits = (SpecParentLimits(agent="boss", denies=denies),)
    verdict = _judge(event, trusted=True)
    assert (verdict.action, verdict.tier) == (TOOL_DENY, "spec-parent-limits")
    assert "'boss'" in verdict.reason


@pytest.mark.parametrize(
    ("entry", "command", "named"),
    [
        (r"ls\s.*touch", "ls x; touch", True),
        (r"ls\s.*touch.*", "ls x; touch kc5.txt", True),
        (r"(fetch|grab) [a-z]+ .*run", "fetch x | run", True),
        (r"ls\s.*touch", "ls x; touch kc5.txt", False),
    ],
    ids=["ends-at-the-match", "runs-on-past-it", "grouped-alternation", "anchored-at-its-end"],
)
def test_an_entry_spanning_a_separator_names_the_chain_it_matches_whole(
    entry: str, command: str, named: bool
) -> None:
    """No command of the chain matches the entry, and the whole line does when it
    ends where the entry ends, as kiro-cli's ``\\z`` reads it."""
    assert shell_denies_match((entry,), command) is named
    tier = _judge(_stamped(command, [entry]), trusted=True).tier
    assert (tier == "spec-denies") is named


def test_a_wildcard_never_crosses_a_newline() -> None:
    """``.*git push.*`` reaches no line past a newline, as Rust's ``.`` does not, so
    a heredoc commit message that mentions it is not refused; it still asks."""
    heredoc = "git commit -m \"$(cat <<'EOF'\nfix: x\n\nthen git push later\nEOF\n)\""
    entry = ".*git push.*"
    assert allowed_commands.denied_text_match((entry,), heredoc, whole_only=True) is False
    assert allowed_commands.denied_text_match((entry,), "x git push y", whole_only=True) is True
    assert shell_denies_match((entry,), heredoc) is None
    event = _stamped(heredoc, [entry, _BESIDE])
    assert event.spec_denied_grant is not None
    assert entry in event.spec_denied_grant.denied_commands
    verdict = _judge(event)
    assert verdict.tier != "spec-denies" and verdict.action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    ("entry", "command"),
    [
        ("yes", "yes $(x)"),
        ("make clean", "make clean $(nproc)"),
        ("touch.*", "(touch kc2rx.txt)"),
        (r"docker\s+push.*", "echo `docker push x`"),
    ],
)
def test_an_entry_anchored_at_its_start_does_not_refuse_what_it_does_not_match_whole(
    entry: str, command: str
) -> None:
    """kiro-cli ran these: nothing is unwrapped, and no leading piece of a line the
    row cannot split is read. The command is not cleared either, so it asks."""
    assert shell_denies_match((entry,), command) is None
    event = _stamped(command, [entry, _BESIDE])
    assert event.spec_denied_grant is not None
    assert entry in event.spec_denied_grant.denied_commands
    verdict = _judge(event)
    assert verdict.tier != "spec-denies" and verdict.action != TOOL_AUTO_APPROVE


def test_a_deny_still_reads_a_plain_command_up_to_a_word_end_only() -> None:
    assert shell_denies_match(("make clean",), "make clean now") is True
    assert shell_denies_match(("make clean",), "make cleanup") is False
    assert shell_denies_match(("make clean",), "make build && make cleanup") is False


def test_a_whole_line_read_that_runs_out_leaves_the_command_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A spent budget refuses nothing and clears nothing: the call is not granted,
    and a Bot's worker holds it."""
    command = "(touch kc2rx.txt)"
    monkeypatch.setattr(allowed_commands, "_MAX_MATCH_STEPS", 10)
    assert shell_denies_match((_REPRO,), command) is None
    verdict = _judge(_stamped(command, [_REPRO], allowedTools=["shell"]))
    assert verdict.tier != "spec-denies" and verdict.action != TOOL_AUTO_APPROVE
    assert unjudged_denies_for_command(_conditional(_REPRO), command) == (_REPRO,)


def test_a_chain_whose_pieces_clear_but_whose_whole_line_runs_out_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each command of the chain fits the budget and the whole line does not, so the
    answer is unknown, never a definite no-match, and a Bot's worker holds it."""
    entry, chain = r".*(touch|mkdir) [0-9]+", "; ".join(["ls abcdefgh"] * 16)
    assert shell_denies_match((entry,), chain) is False
    assert unjudged_denies_for_command(_conditional(entry), chain) == ()
    monkeypatch.setattr(allowed_commands, "_MAX_MATCH_STEPS", 500)
    assert shell_denies_match((entry,), chain) is None
    assert unjudged_denies_for_command(_conditional(entry), chain) == (entry,)


def test_a_non_ascii_command_under_an_ascii_read_entry_is_not_refused_or_granted() -> None:
    """The named residual: ``\\b``, ``\\s`` and ``\\S`` are read in ASCII, so a line
    holding a non-ASCII character is one the entry cannot judge."""
    command = "(touch kc2rx.txt) # \u00e9"
    assert shell_denies_match((_REPRO,), command) is None
    verdict = _judge(_stamped(command, [_REPRO], allowedTools=["shell"]))
    assert verdict.tier != "spec-denies" and verdict.action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "posix"])
def test_each_windows_reading_of_the_line_is_read_whole(
    windows: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lone ``&`` keeps the line from splitting; on Windows the reading with its
    program word as Windows names it matches ``git push.*`` whole."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    named = True if windows else None
    assert shell_denies_match(("git push.*",), "Git.EXE push origin x & echo done") is named
    assert shell_denies_match(("git push.*",), "GIT push origin x &") is named


def test_the_notice_says_what_the_gate_refuses_and_what_still_runs() -> None:
    entry = ["shell.deniedCommands: x (refused by Kiro Crew's gate)"]
    [ordinary] = deny_sentences("a", entry, [], worker=False)
    assert "and any command line they match whole." in ordinary
    assert "Any other command runs without a refusal" in ordinary
    for residual in (
        "a ( ) group under an entry that does not start with .*",
        "a non-ASCII character under an entry using \\b, \\w, \\s, \\d or (?i)",
        f"over {allowed_commands.MAX_COMMAND_LENGTH:,} characters",
        "too costly to check",
    ):
        assert residual in ordinary, residual
    [worker] = deny_sentences("a", entry, [], worker=True)
    assert "and any command line they match whole." in worker
    assert "runs without a refusal" not in worker
    assert worker.endswith(
        "so this Bot's worker refuses such a command, and any command with a "
        "redirect, unless it is read-only."
    )
    [refused] = deny_sentences("a", entry, [], worker=False, shell_refused=True)
    assert refused.endswith("and any command line they match whole.")

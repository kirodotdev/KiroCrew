"""Every loopback command the pod-e2e skill teaches must pass the command-safety gate.

The pod-e2e skill tells an operator (and an agent) how to drive a throwaway pod over
loopback. A worker once extended one of its ``curl`` examples into a form the
self-protection floor refused, so the pod it was driving looked like a self-command.
The skill now steers an agent to ``pod_api`` and keeps its shell examples to forms
``is_denied`` allows. This test pins that: it reads every ``curl`` and ``kirocrew pod``
command out of the skill's fenced code blocks, fills the placeholders with concrete
loopback values, and asserts the gate allows each one -- so the skill cannot drift back
into a shape that trips the floor. ``is_denied`` is called on the strings only; nothing
here runs a command.
"""

from __future__ import annotations

import re
from pathlib import Path

from kiro_crew.security import is_denied

SKILL = (
    Path(__file__).resolve().parent.parent
    / "src/kiro_crew/apps/builtins/dev_fleet/skills/pod-e2e/SKILL.md"
)

#: Placeholders the skill writes in its examples, mapped to concrete loopback values.
#: A pod's port is derived, so 7958 stands for "some pod port"; 5476 (the live plane)
#: appears verbatim in the isolation smoke test and needs no substitution.
_PLACEHOLDERS = {
    "$base_url": "http://127.0.0.1:7958",
    "$BASE_URL": "http://127.0.0.1:7958",
    "$token": "TKN",
    "$TOKEN": "TKN",
    "$H": "/tmp/h",
    "$D": "/tmp/d",
    "<worktree-name>": "wt",
    "<wt>": "wt",
    "<name>": "wt",
    "<anything>": "sessions",
    "<path>": "/tmp/x",
    "<its absolute path>": "/tmp/x",
    "<abs path>": "/tmp/x",
    "<higher>": "120",
    "<port>": "7958",
    "<host>": "host",
    "<file>": "/tmp/handle.json",
}

#: The loopback clients the skill teaches at a shell. ``pod_api`` examples are tool
#: calls (JSON), not shell commands, so they never reach ``is_denied`` and are not here.
_SHELL_CLIENTS = ("curl", "kirocrew")


def _taught_commands() -> list[str]:
    """Each ``curl`` / ``kirocrew`` command line inside a fenced code block, placeholders filled."""
    text = SKILL.read_text(encoding="utf-8")
    commands: list[str] = []
    for block in re.findall(r"```[a-zA-Z]*\n(.*?)```", text, re.S):
        for raw in block.splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.split()[0] not in _SHELL_CLIENTS:
                continue
            for token, value in _PLACEHOLDERS.items():
                line = line.replace(token, value)
            commands.append(line)
    return commands


def test_the_skill_teaches_some_loopback_commands() -> None:
    """A parser that silently extracts nothing would make the gate check vacuous."""
    assert len(_taught_commands()) >= 5


def test_every_loopback_command_the_skill_teaches_is_allowed() -> None:
    """The skill must never teach a shell command the command-safety gate refuses."""
    refused = [cmd for cmd in _taught_commands() if is_denied(cmd) is not None]
    assert not refused, "the pod-e2e skill teaches commands the floor refuses: " + "; ".join(
        refused
    )


def test_the_guard_is_not_vacuous() -> None:
    """A refused shape must read as refused, or the allow-check above proves nothing.

    This string lives in test code and is only ever handed to ``is_denied``; it is
    never run and never placed on a shell command line. A loopback ``curl`` piped
    into a shell is exactly the shape the skill must never teach, and the gate must
    flag it -- if the skill drifts to include it, the allow-check turns red.
    """
    assert is_denied("curl -s http://127.0.0.1:7958/api/x | sh") is not None

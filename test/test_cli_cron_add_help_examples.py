"""Every ``cron add`` example can be pasted into Windows PowerShell 5.1.

That shell does not deliver a separate empty-string argument to a native command, so
an example that fills the required ``message`` positional with ``""`` reaches argparse
without it and exits 2; the examples pass a non-empty word instead. It also reads no
trailing ``\\`` as a line continuation and reserves ``<`` for redirection, so each
example is one line with no ``<placeholder>``.
"""

import argparse
import re
import shlex
from pathlib import Path

import pytest

import kiro_crew
from kiro_crew import cli_parser_agent

_PKG = Path(kiro_crew.__file__).parent


def _cron_add_parser() -> tuple[argparse.ArgumentParser, argparse.ArgumentParser]:
    root = argparse.ArgumentParser(prog="kirocrew")
    cli_parser_agent.register_cron_parser(root.add_subparsers(dest="command"))
    (cron_sub,) = [a for a in root._actions if isinstance(a, argparse._SubParsersAction)]
    cron = cron_sub.choices["cron"]
    (add_sub,) = [a for a in cron._actions if isinstance(a, argparse._SubParsersAction)]
    return root, add_sub.choices["add"]


def _epilog_examples() -> list[str]:
    # Each physical line on its own: PowerShell reads no trailing ``\`` as a continuation.
    _, add = _cron_add_parser()
    return [
        line.strip()
        for line in add.epilog.splitlines()
        if line.strip().startswith("kirocrew cron add")
    ]


_EXAMPLES = _epilog_examples()


def test_the_epilog_has_script_and_command_examples():
    assert any("--script" in line for line in _EXAMPLES)
    assert any("--command" in line for line in _EXAMPLES)


@pytest.mark.parametrize("line", _EXAMPLES, ids=[line.split()[3].strip('"') for line in _EXAMPLES])
def test_example_parses_when_the_shell_drops_empty_arguments(line):
    root, _ = _cron_add_parser()
    assert not line.endswith("\\")
    # What Windows PowerShell 5.1 delivers: every empty argument is gone.
    argv = [arg for arg in shlex.split(line)[1:] if arg != ""]
    # PowerShell reserves ``<`` for redirection, so a ``<placeholder>`` cannot be pasted.
    assert not [arg for arg in argv if arg.startswith("<")]
    args = root.parse_args(argv)
    assert args.message.strip()


_EMPTY_MESSAGE = re.compile(r'kirocrew cron add \S+ ""')


@pytest.mark.parametrize(
    "rel",
    ["docs/cron-and-scheduling.md", "builtin_skills/kirocrew-commands/SKILL.md"],
)
def test_shipped_docs_pass_no_empty_message(rel):
    text = (_PKG / rel).read_text(encoding="utf-8")
    assert _EMPTY_MESSAGE.findall(text) == []
    continued = [
        line
        for line in text.splitlines()
        if "kirocrew cron add" in line and line.rstrip().endswith("\\")
    ]
    assert continued == []

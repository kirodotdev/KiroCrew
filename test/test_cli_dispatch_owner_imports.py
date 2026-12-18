"""A command whose handler has an owner is dispatched from that owner, not the facade.

``kiro_crew.cli_commands`` imports every command's owner (about 620 modules, 0.5 s) so that
every name still resolves through it. ``kirocrew cron list`` or ``spawn list`` needs one owner.
The dispatch branches below import their handler from its owner module, and the owners leave
the facade unloaded. The check runs in a fresh interpreter: the warm test process holds it.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.testing.wait import default_timeout

#: Command -> the owner module its dispatch branch imports the handler from.
_OWNER_OF = {
    "cron": "kiro_crew.cli_commands_cron",
    "spawn": "kiro_crew.cli_commands_gateway_api",
    "learn": "kiro_crew.cli_commands_learn",
    "artifact": "kiro_crew.cli_commands_gateway_api",
    "memory": "kiro_crew.cli_commands_memory",
    "security": "kiro_crew.cli_commands_security",
    "policy": "kiro_crew.cli_commands_security",
    "usage": "kiro_crew.cli_commands_usage",
    "agent": "kiro_crew.cli_commands_agent",
    "workspace": "kiro_crew.cli_commands_workspace",
    "app": "kiro_crew.cli_commands_app",
    "eval": "kiro_crew.cli_commands_eval",
}

_FACADE = "kiro_crew.cli_commands"

pytestmark = pytest.mark.xdist_group(name="cold_child_cli_dispatch_owner_imports")


def _branch_imports() -> dict[str, set[str]]:
    """Command -> the modules its ``main()`` branch imports (``from a import b`` counts ``a``)."""
    from kiro_crew import cli

    tree = ast.parse(Path(cli.__file__).read_text(encoding="utf-8"))
    found: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)):
            continue
        if len(node.test.comparators) != 1:
            continue
        left, right = node.test.left, node.test.comparators[0]
        if not (
            isinstance(left, ast.Attribute)
            and left.attr == "command"
            and isinstance(right, ast.Constant)
            and right.value in _OWNER_OF
        ):
            continue
        modules: set[str] = set()
        for stmt in node.body:
            for inner in ast.walk(stmt):
                if isinstance(inner, ast.ImportFrom) and inner.module:
                    modules.add(inner.module)
        found[right.value] = modules
    return found


def test_each_listed_command_is_found_in_main() -> None:
    assert set(_branch_imports()) == set(_OWNER_OF)


@pytest.mark.parametrize("command", sorted(_OWNER_OF))
def test_a_command_with_an_owner_is_dispatched_from_it(command: str) -> None:
    modules = _branch_imports()[command]
    assert _FACADE not in modules, f"{command} imports its handler through the facade"
    assert _OWNER_OF[command] in modules, f"{command} does not import from its owner"


#: Command line -> the facade name its branch calls, for the commands with a one-word action.
_FACADE_PATCHED = {
    ("cron", "list"): "_cron",
    ("spawn", "list"): "_spawn",
    ("learn", "list"): "_learn",
    ("artifact", "list"): "_artifact",
    ("memory", "list"): "_memory_cmd",
    ("security", "audit"): "_security",
    ("policy", "show"): "_policy",
    ("usage",): "_usage_report",
    ("agent", "list"): "_handle_agent",
    ("workspace", "list"): "_handle_workspace",
    ("app", "list"): "_handle_app",
}


@pytest.mark.parametrize(("argv", "name"), sorted(_FACADE_PATCHED.items()))
def test_a_patch_through_the_facade_still_reaches_the_branch(
    argv: tuple[str, ...], name: str
) -> None:
    """The facade writes a patch of its name to the owner that holds it, so a test that
    patches ``kiro_crew.cli_commands.<name>`` still stubs the handler ``main()`` calls."""
    calls: list[str] = []
    with (
        patch.object(sys, "argv", ["kirocrew", *argv]),
        patch(f"{_FACADE}.{name}", lambda _ns: calls.append(name)),
    ):
        from kiro_crew.cli import main

        main()
    assert calls == [name]


def test_the_owners_leave_the_facade_unloaded() -> None:
    import kiro_crew

    owners = sorted(set(_OWNER_OF.values()))
    code = (
        "import importlib, sys\n"
        f"for name in {owners!r}:\n"
        "    importlib.import_module(name)\n"
        f"print({_FACADE!r} in sys.modules)\n"
    )
    res = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        env={**os.environ, "PYTHONPATH": str(Path(kiro_crew.__file__).resolve().parents[1])},
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "False"

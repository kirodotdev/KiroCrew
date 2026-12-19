"""A command whose handler has an owner is dispatched from that owner, not the facade.

``kiro_crew.cli_commands`` imports every command's owner (about 620 modules, 0.5 s) and
``kiro_crew.cli_server`` the session, context and memory layers (about 1,200 modules, 1 s),
so that every name still resolves through them. ``kirocrew cron list`` or ``gateway-pid``
needs one owner. The dispatch branches below import their handler from its owner module,
and the owners leave their facade unloaded. The check runs in a fresh interpreter: the warm
test process holds it.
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

_COMMANDS_FACADE = "kiro_crew.cli_commands"
_SERVER_FACADE = "kiro_crew.cli_server"

#: Facade -> command -> the owner modules its dispatch branch imports its handlers from.
_OWNERS_OF: dict[str, dict[str, tuple[str, ...]]] = {
    _COMMANDS_FACADE: {
        "cron": ("kiro_crew.cli_commands_cron",),
        "spawn": ("kiro_crew.cli_commands_gateway_api",),
        "learn": ("kiro_crew.cli_commands_learn",),
        "artifact": ("kiro_crew.cli_commands_gateway_api",),
        "memory": ("kiro_crew.cli_commands_memory",),
        "security": ("kiro_crew.cli_commands_security",),
        "policy": ("kiro_crew.cli_commands_security",),
        "usage": ("kiro_crew.cli_commands_usage",),
        "agent": ("kiro_crew.cli_commands_agent",),
        "workspace": ("kiro_crew.cli_commands_workspace",),
        "app": ("kiro_crew.cli_commands_app",),
        "eval": ("kiro_crew.cli_commands_eval",),
        "secrets": ("kiro_crew.cli_commands_secrets",),
        "tailnet": ("kiro_crew.cli_commands_tailnet",),
        "telemetry": ("kiro_crew.cli_commands_telemetry",),
        "pod": ("kiro_crew.cli_commands_pod",),
    },
    _SERVER_FACADE: {
        "stop": ("kiro_crew.cli_server_stop",),
        "gateway-pid": ("kiro_crew.cli_server_stop",),
        "restart": ("kiro_crew.cli_server_restart",),
        "update": ("kiro_crew.cli_server_update", "kiro_crew.cli_server_requests"),
        "grants": ("kiro_crew.cli_server_requests",),
        "logout": ("kiro_crew.cli_server_requests",),
    },
}

_DISPATCHED = sorted(
    (facade, command) for facade, commands in _OWNERS_OF.items() for command in commands
)

pytestmark = pytest.mark.xdist_group(name="cold_child_cli_dispatch_owner_imports")


def _branch_imports() -> dict[str, set[str]]:
    """Command -> the modules its ``main()`` branch imports (``from a import b`` counts ``a``)."""
    from kiro_crew import cli

    listed = {command for _facade, command in _DISPATCHED}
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
            and right.value in listed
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
    assert set(_branch_imports()) == {command for _facade, command in _DISPATCHED}


@pytest.mark.parametrize(("facade", "command"), _DISPATCHED)
def test_a_command_with_an_owner_is_dispatched_from_it(facade: str, command: str) -> None:
    modules = _branch_imports()[command]
    assert facade not in modules, f"{command} imports its handler through the facade"
    for owner in _OWNERS_OF[facade][command]:
        assert owner in modules, f"{command} does not import from {owner}"


#: Facade, command line -> the facade name its branch calls. The gateway-control lines name a
#: port nothing listens on and a pid-pinned stop, the forms that reach the handler directly.
_FACADE_PATCHED = {
    (_COMMANDS_FACADE, ("cron", "list")): "_cron",
    (_COMMANDS_FACADE, ("spawn", "list")): "_spawn",
    (_COMMANDS_FACADE, ("learn", "list")): "_learn",
    (_COMMANDS_FACADE, ("artifact", "list")): "_artifact",
    (_COMMANDS_FACADE, ("memory", "list")): "_memory_cmd",
    (_COMMANDS_FACADE, ("security", "audit")): "_security",
    (_COMMANDS_FACADE, ("policy", "show")): "_policy",
    (_COMMANDS_FACADE, ("usage",)): "_usage_report",
    (_COMMANDS_FACADE, ("agent", "list")): "_handle_agent",
    (_COMMANDS_FACADE, ("workspace", "list")): "_handle_workspace",
    (_COMMANDS_FACADE, ("app", "list")): "_handle_app",
    (_COMMANDS_FACADE, ("secrets", "import")): "_handle_secrets",
    (_COMMANDS_FACADE, ("tailnet", "status")): "_tailnet",
    (_COMMANDS_FACADE, ("telemetry", "status")): "_telemetry",
    (_COMMANDS_FACADE, ("pod", "ls")): "_pod",
    (_SERVER_FACADE, ("stop", "--port", "1", "--expect-pid", "2")): "_stop",
    (_SERVER_FACADE, ("gateway-pid", "--port", "1")): "_gateway_pid",
    (_SERVER_FACADE, ("restart", "--port", "1")): "_restart",
    (_SERVER_FACADE, ("update",)): "_update",
    (_SERVER_FACADE, ("update", "approve")): "_update_approve",
    (_SERVER_FACADE, ("grants", "--port", "1", "list")): "_grants",
    (_SERVER_FACADE, ("logout", "--port", "1")): "_logout",
}


@pytest.mark.parametrize(
    ("facade", "argv", "name"),
    sorted((facade, argv, name) for (facade, argv), name in _FACADE_PATCHED.items()),
)
def test_a_patch_through_the_facade_still_reaches_the_branch(
    facade: str, argv: tuple[str, ...], name: str
) -> None:
    """The facade writes a patch of its name to the owner that holds it, so a test that
    patches ``<facade>.<name>`` still stubs the handler ``main()`` calls."""
    calls: list[str] = []
    with (
        patch.object(sys, "argv", ["kirocrew", *argv]),
        patch(f"{facade}.{name}", lambda *_args, **_kwargs: calls.append(name)),
    ):
        from kiro_crew.cli import main

        main()
    assert calls == [name]


@pytest.mark.parametrize("facade", sorted(_OWNERS_OF))
def test_the_owners_leave_their_facade_unloaded(facade: str) -> None:
    import kiro_crew

    owners = sorted({owner for owners in _OWNERS_OF[facade].values() for owner in owners})
    code = (
        "import importlib, sys\n"
        f"for name in {owners!r}:\n"
        "    importlib.import_module(name)\n"
        f"print({facade!r} in sys.modules)\n"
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

"""``import kiro_crew.cli_server`` must not load the gateway process or the dashboard handlers.

``kirocrew stop``, ``restart``, ``logs``, ``logout`` and ``gateway-pid`` import
``cli_server`` and never start the gateway. ``run_gateway`` (from ``slack.gateway``) and the
dashboard fallback-page marker (from ``dashboard.handlers.core``) were bound at module scope,
so each of them loaded the whole handler tree, numpy and the channel adapters. ``kirocrew
token``, ``status``, ``service``, ``sandbox`` and ``logs`` import only their owners
(``cli_server_requests``, ``cli_server_status``, ``cli_server_service``), which leave the facade
and its session, context and vector-memory imports unloaded. The checks run in a fresh
interpreter: the warm test process already holds them.
"""

from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import default_timeout

# One cold child serves both import checks; keep them on one worker.
pytestmark = pytest.mark.xdist_group(name="cold_child_cli_server_import_weight")


def _child_env() -> dict[str, str]:
    """Point the child at the ``kiro_crew`` under test, not whichever copy is installed."""
    import kiro_crew

    return {**os.environ, "PYTHONPATH": str(Path(kiro_crew.__file__).resolve().parents[1])}


_DEFERRED = (
    "kiro_crew.slack.gateway",
    "kiro_crew.dashboard.handlers",
    "kiro_crew.dashboard.handlers.core",
)

#: What the commands dispatched from an owner must not load: the facade itself, and the
#: modules its ``gateway`` and ``run`` commands import (~1,200 modules between them).
_FACADE_ONLY = (
    "kiro_crew.cli_server",
    "kiro_crew.session",
    "kiro_crew.context",
    "kiro_crew.taskrunner",
    "kiro_crew.vector_memory",
    "kiro_crew.history",
    "numpy",
)


@pytest.fixture(scope="module")
def cold_imports(tmp_path_factory: pytest.TempPathFactory) -> dict[str, list[str]]:
    """One fresh interpreter: the owners' imports first, then the facade's on top."""
    code = (
        "import sys\n"
        "import kiro_crew.cli_server_requests, kiro_crew.cli_server_status\n"
        "import kiro_crew.cli_server_service\n"
        f"owners = [m for m in {list(_FACADE_ONLY)!r} if m in sys.modules]\n"
        "import kiro_crew.cli_server\n"
        f"facade = [m for m in {list(_DEFERRED)!r} if m in sys.modules]\n"
        "print(repr({'owners': owners, 'facade': facade}))\n"
    )
    res = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        cwd=tmp_path_factory.mktemp("cold_imports"),
        env=_child_env(),
    )
    assert res.returncode == 0, res.stderr
    return ast.literal_eval(res.stdout.strip())


def test_cli_server_import_leaves_the_gateway_process_modules_unloaded(
    cold_imports: dict[str, list[str]],
) -> None:
    assert cold_imports["facade"] == []


def test_the_dispatched_owners_leave_the_facade_unloaded(
    cold_imports: dict[str, list[str]],
) -> None:
    assert cold_imports["owners"] == []


def _imported_modules(body: list[ast.stmt]) -> set[str]:
    """Every module an import in *body* loads, ``from a import b`` counting ``a`` and ``a.b``."""
    names: set[str] = set()
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
                names.update(f"{node.module}.{alias.name}" for alias in node.names)
    return names


#: The ``main()`` branches that dispatch from an owner, never through the facade.
_OWNER_DISPATCHED = ("token", "status", "service", "sandbox", "logs")


def test_cli_dispatch_from_an_owner_never_imports_the_facade() -> None:
    from kiro_crew import cli

    tree = ast.parse(Path(cli.__file__).read_text(encoding="utf-8"))
    branches: dict[str, set[str]] = {}
    for node in ast.walk(tree):
        if not (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)):
            continue
        if len(node.test.comparators) != 1:
            continue
        left, right = node.test.left, node.test.comparators[0]
        if (
            isinstance(left, ast.Attribute)
            and left.attr == "command"
            and isinstance(right, ast.Constant)
            and right.value in _OWNER_DISPATCHED
        ):
            branches[right.value] = _imported_modules(node.body)
    assert set(branches) == set(_OWNER_DISPATCHED)
    for command, modules in branches.items():
        assert "kiro_crew.cli_server" not in modules, command


def test_run_gateway_seam_forwards_to_the_gateway_module(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew import cli_server
    from kiro_crew.slack import gateway

    seen: dict[str, object] = {}

    async def _fake(cfg, **kwargs):
        seen["cfg"] = cfg
        seen["kwargs"] = kwargs
        return "ran"

    monkeypatch.setattr(gateway, "run_gateway", _fake)

    assert asyncio.run(cli_server.run_gateway("cfg", no_crons=True)) == "ran"
    assert seen == {"cfg": "cfg", "kwargs": {"no_crons": True}}


def test_the_fallback_page_marker_has_one_definition() -> None:
    from kiro_crew import cli_server, cli_server_requests
    from kiro_crew.dashboard import urls
    from kiro_crew.dashboard.handlers import core

    marker = urls.DASHBOARD_HTML_NOT_FOUND_MARKER
    assert marker == "Dashboard HTML not found"
    assert core.DASHBOARD_HTML_NOT_FOUND_MARKER is marker
    assert cli_server.DASHBOARD_HTML_NOT_FOUND_MARKER is marker
    assert cli_server_requests.DASHBOARD_HTML_NOT_FOUND_MARKER is marker
    assert core._DASHBOARD_HTML_NOT_FOUND.startswith(f"<h1>{marker}</h1>")

"""Regression guards for cli.py's module-scope import weight.

The ``cli_commands_*`` owners, ``cli_server`` and ``dashboard.state`` (numpy) are imported
inside the ``main()`` branch that uses each; at module scope every CLI call and MCP stdio
server would pay ~1.3 s and ~112 MB. Pinned: a fresh import loads none of them, every local
import in ``main()`` and the ``cli_parser_*`` registrars resolves, the stdio servers
still answer, and ``boot_platform`` runs before mcp-core dispatch.

Fresh-interpreter checks run in subprocesses: the warm test process has the heavy
modules already, so an in-process ``sys.modules`` assertion would be vacuous.
"""

from __future__ import annotations

import ast
import contextlib
import importlib
import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

from kiro_crew import cli
from kiro_crew.platform import PlatformCompositionError

_SRC = Path(__file__).resolve().parent.parent / "src"
_CLI_PY = _SRC / "kiro_crew" / "cli.py"
#: The modules holding the parser registrars ``main()`` calls before it parses.
_CLI_PARSER_PYS = tuple(
    _SRC / "kiro_crew" / f"cli_parser_{part}.py" for part in ("gateway", "agent", "admin")
)

#: Modules that must NOT load as a side effect of ``import kiro_crew.cli``.
#: Each entry names a measured cost: cli_commands/cli_server are the two
#: deferred dispatch-table modules (~1.1 s combined), slack.gateway is
#: cli_server's heaviest edge, dashboard.state → vector_memory → numpy is the
#: ~56 MB RSS chain. The cli_commands_* modules are cli_commands' owners, which load
#: with it; one of them loading here is the same cost. cli_setup, cli_doctor and
#: cli_chat hold the setup, doctor and chat commands, and acp.client is the edge all
#: three import (~0.4 s of import time together); cli.py reads their functions on use.
#: The tunnel keeper, the SSH tunnel manager under it and aiohttp load when ``kirocrew
#: desktop tunnel`` runs, so no other command line pays for them. The stall watchdog and
#: the service package load only for a gateway that has an alarm to clear or a live target.
_BANNED_AFTER_CLI_IMPORT = (
    "kiro_crew.cli_commands",
    "kiro_crew.cli_commands_workspace",
    "kiro_crew.cli_commands_memory",
    "kiro_crew.cli_commands_gateway_api",
    "kiro_crew.cli_commands_app",
    "kiro_crew.cli_commands_agent",
    "kiro_crew.cli_commands_cron",
    "kiro_crew.cli_commands_security",
    "kiro_crew.cli_commands_eval",
    "kiro_crew.cli_commands_learn",
    "kiro_crew.cli_commands_secrets",
    "kiro_crew.cli_commands_usage",
    "kiro_crew.cli_commands_tailnet",
    "kiro_crew.cli_commands_telemetry",
    "kiro_crew.cli_commands_pod",
    "kiro_crew.cli_server",
    "kiro_crew.slack.gateway",
    "kiro_crew.dashboard.state",
    "kiro_crew.vector_memory",
    "numpy",
    "kiro_crew.cli_setup",
    "kiro_crew.cli_doctor",
    "kiro_crew.cli_chat",
    "kiro_crew.acp.client",
    "kiro_crew.instances.tunnel_keeper",
    "kiro_crew.instances.ssh_tunnel_manager",
    "aiohttp",
    "kiro_crew.dashboard.loop_watchdog",
    "kiro_crew.service",
)


def test_cli_import_does_not_load_heavy_modules(tmp_path: Path) -> None:
    """Ratchet: ``import kiro_crew.cli`` must stay free of the deferred modules.

    If this fails, a module-scope import (direct or transitive) reached one of
    the banned modules again — move it into the dispatch branch that needs it
    instead of deleting it from the list.
    """
    code = (
        "import sys; "
        "import kiro_crew.cli; "
        "banned = " + repr(list(_BANNED_AFTER_CLI_IMPORT)) + "; "
        "present = [m for m in banned if m in sys.modules]; "
        "print(repr(present))"
    )
    # cwd=tmp_path: a child inherits pytest's CWD (the checkout) unless told
    # otherwise. PYTHONPATH names the folder holding the kiro_crew this process
    # imported, so the child measures the tree under test, not whichever copy the
    # interpreter has installed.
    res = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", code],
        capture_output=True,
        text=True, encoding="utf-8",
        timeout=120,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(Path(cli.__file__).resolve().parents[1])},
    )
    assert res.returncode == 0, f"import kiro_crew.cli failed:\n{res.stderr}"
    present = ast.literal_eval(res.stdout.strip())
    assert present == [], (
        f"module-scope import of kiro_crew.cli loaded deferred modules: {present}. "
        "A new (or moved-back) module-scope import reaches them — defer it into "
        "the main() dispatch branch that uses it."
    )


def _local_imports_in_main() -> list[tuple[str, str]]:
    """(module, name) for every function-local kiro_crew import inside main(), the
    ``cli_parser_*`` registrar functions it calls to build its parser, and the functions of
    ``gateway_entry``, which start the gateway for it."""
    tree = ast.parse(_CLI_PY.read_text(encoding="utf-8"))
    main_fn = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "main"
    )
    # The gateway's steps are ``main()``'s too: it calls ``gateway_entry.start`` for them.
    registrars = [
        node
        for path in (*_CLI_PARSER_PYS, _SRC / "kiro_crew" / "gateway_entry.py")
        for node in ast.parse(path.read_text(encoding="utf-8")).body
        if isinstance(node, ast.FunctionDef)
    ]
    found: list[tuple[str, str]] = []
    for fn in [main_fn, *registrars]:
        for node in ast.walk(fn):
            if isinstance(node, ast.ImportFrom) and node.module and (
                node.module == "kiro_crew" or node.module.startswith("kiro_crew.")
            ):
                for alias in node.names:
                    found.append((node.module, alias.name))
    return found


def test_main_contains_the_deferred_dispatch_imports() -> None:
    """The dispatch imports really are function-local (not silently hoisted back)."""
    local = _local_imports_in_main()
    modules = {mod for mod, _ in local}
    # Each command imports its handler from its cli_commands_* owner, never the facade.
    assert "kiro_crew.cli_commands" not in modules
    assert "kiro_crew.cli_commands_cron" in modules
    assert "kiro_crew.cli_server" in modules
    assert "kiro_crew.dashboard.state" in modules
    # Coherence check: the dispatch chain defers a substantial name set, not a remnant.
    assert len(local) >= 25, f"expected >=25 deferred imports in main(), found {len(local)}"


@pytest.mark.parametrize(
    "module,name",
    _local_imports_in_main(),
    ids=lambda v: v if isinstance(v, str) else repr(v),
)
def test_every_deferred_dispatch_import_resolves(module: str, name: str) -> None:
    """Each ``from <module> import <name>`` inside main() or a registrar it calls resolves.

    This is the compile-time check the deferral gave up: a typo in a moved
    import would otherwise surface only when a user runs that subcommand.
    """
    mod = importlib.import_module(module)
    if not hasattr(mod, name) and hasattr(mod, "__path__"):
        # ``from <package> import <name>`` imports a submodule nothing has loaded yet.
        with contextlib.suppress(ModuleNotFoundError):
            importlib.import_module(f"{module}.{name}")
    assert hasattr(mod, name), f"main() imports {name} from {module}, which lacks it"


def _read_line(
    proc: subprocess.Popen, subcommand: str, what: str, budget: float = 30.0
) -> str:
    """One handshake line within ``budget``, or a named failure — never a blocked worker.

    A bare ``readline()`` on a silent server blocks until the suite timeout, and on
    Windows (no SIGALRM) that kills the xdist worker and leaks the child. A daemon
    thread with a join deadline turns it into a named failure; 30s stays under the
    suite timeout.
    """
    stream = proc.stdout
    assert stream is not None
    box: list[str] = []
    reader = threading.Thread(target=lambda: box.append(stream.readline()), daemon=True)
    reader.start()
    reader.join(budget)
    assert box, f"{subcommand}: no {what} response within {budget}s"
    return box[0]


def _stdio_roundtrip(subcommand: str, tmp_path: Path) -> list[str]:
    """Start ``kirocrew <subcommand>`` over stdio; return the tools/list names."""
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", "-m", "kiro_crew", subcommand],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True, encoding="utf-8",
        # Confined to the test's directory: the server is pinned to a
        # throwaway home already, and its cwd must not be the checkout either.
        cwd=tmp_path,
        env={
            **os.environ,
            "KIROCREW_HOME": str(tmp_path / "home"),
        },
    )
    try:
        init = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "test-cli-lazy-imports", "version": "0"},
            },
        }
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write(json.dumps(init) + "\n")
        proc.stdin.flush()
        line = _read_line(proc, subcommand, "initialize")
        assert line, f"{subcommand}: no initialize response (stderr: {proc.stderr.read()[:500]})"
        resp = json.loads(line)
        assert resp.get("id") == 1 and "result" in resp, f"bad initialize response: {resp}"
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}) + "\n")
        proc.stdin.flush()
        line2 = _read_line(proc, subcommand, "tools/list")
        assert line2, f"{subcommand}: no tools/list response"
        resp2 = json.loads(line2)
        assert resp2.get("id") == 2 and "result" in resp2, f"bad tools/list response: {resp2}"
        return [t["name"] for t in resp2["result"]["tools"]]
    finally:
        # Escalate, and never raise from the finally: a TimeoutExpired out of
        # `wait()` would REPLACE the real assertion failure above with a
        # teardown error and still abandon the server. SIGTERM is fatal to
        # `run_mcp_stdio_loop` (it installs no handler), so the kill step is
        # the belt-and-braces case of a child wedged in boot.
        for step in (proc.terminate, proc.kill):
            try:
                step()
                proc.wait(timeout=10)
                break
            except subprocess.TimeoutExpired:
                continue


@pytest.mark.parametrize("subcommand", ["mcp-core", "mcp-cron"])
def test_mcp_stdio_server_answers_initialize_and_tools_list(
    subcommand: str, tmp_path: Path
) -> None:
    """The stdio servers still boot and serve through the real CLI dispatch."""
    tools = _stdio_roundtrip(subcommand, tmp_path)
    assert len(tools) > 0, f"{subcommand} returned an empty tool table"


def test_boot_platform_runs_before_mcp_core_dispatch(monkeypatch) -> None:
    """Security prelude ordering survives the deferral.

    ``boot_platform`` must fire before the mcp-core branch imports and starts
    the server — the fail-closed contract is that a non-standalone profile
    with no security overlay never reaches ``run_mcp_core_server``.
    """
    order: list[str] = []

    monkeypatch.setattr(
        cli, "boot_platform", lambda *_a, **_k: order.append("boot_platform")
    )

    fake_mcp_core = types.ModuleType("kiro_crew.mcp_core")
    fake_mcp_core.run_mcp_core_server = lambda: order.append("dispatch")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "kiro_crew.mcp_core", fake_mcp_core)

    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", "mcp-core"])
    cli.main()

    assert order == ["boot_platform", "dispatch"]


def test_platform_composition_error_still_aborts_mcp_core(monkeypatch, capsys) -> None:
    """A composition failure aborts BEFORE dispatch — no silent downgrade."""

    def _raise(*_a, **_k):
        raise PlatformCompositionError("companion missing")

    monkeypatch.setattr(cli, "boot_platform", _raise)

    dispatched: list[bool] = []
    fake_mcp_core = types.ModuleType("kiro_crew.mcp_core")
    fake_mcp_core.run_mcp_core_server = lambda: dispatched.append(True)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "kiro_crew.mcp_core", fake_mcp_core)

    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", "mcp-core"])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert exited.value.code == 1
    assert dispatched == [], "mcp-core dispatched despite a failed platform composition"
    err = capsys.readouterr().err
    assert "❌ companion missing" in err
    assert "Traceback" not in err


def test_a_policy_error_reaches_policy_validate_as_one_line(monkeypatch, capsys) -> None:
    """`kirocrew policy validate` on a policy with a typo'd key: the error the
    composition raised, on one line with exit 1, and the command never runs."""

    def _raise(*_a, **_k):
        raise PlatformCompositionError("unknown governed key 'sandbox.enabeld' (fail-closed)")

    monkeypatch.setattr(cli, "boot_platform", _raise)
    ran: list[bool] = []
    monkeypatch.setattr(
        "kiro_crew.cli_commands._policy", lambda *_a, **_k: ran.append(True)
    )
    monkeypatch.setattr(cli.sys, "argv", ["kirocrew", "policy", "validate"])
    with pytest.raises(SystemExit) as exited:
        cli.main()
    assert exited.value.code == 1
    assert ran == []
    err = capsys.readouterr().err
    assert "❌ unknown governed key 'sandbox.enabeld' (fail-closed)" in err
    assert "kirocrew doctor" in err
    assert "Traceback" not in err

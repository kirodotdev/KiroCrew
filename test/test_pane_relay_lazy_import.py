"""The pane relay module is not imported on the gateway boot path.

``instance_pane_relay_route`` pulls in the generated 500-entry route allowlist,
the classifier and compiled regexes. Registering the dashboard's connection
routes must NOT import it: the relay is default-off and answers a plain 404 while
off, so paying that import on every boot would be work on the boot path for a
disabled subsystem (the repo's boot-path rule). ``connections.register`` wires a
lazy handler that imports the implementation on the first request instead.

The check runs in a FRESH interpreter: the warm pytest process has the module
already (other tests import it), so an in-process ``sys.modules`` assertion would
be vacuous. One child serves every check in this module: it records whether the
module is loaded after registering the routes, then again after calling the lazy
handler.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.xdist_group(name="pane_relay_lazy_import_child")

_SRC = Path(__file__).resolve().parent.parent / "src"
_CONNECTIONS_PY = _SRC / "kiro_crew" / "dashboard" / "routes" / "connections.py"
_RELAY_MODULE = "kiro_crew.dashboard.instance_pane_relay_route"

_CHILD_PROGRAM = """
import sys, asyncio, contextlib
from aiohttp import web
from kiro_crew.dashboard.routes import connections

app = web.Application()
connections.register(app)
after_register = {mod} in sys.modules
mint_after_register = "kiro_crew.dashboard.instance_pane_relay" in sys.modules

# Call the lazy handler with a dummy request; it imports the module, then calls
# the real handler which raises on the dummy request. Only the IMPORT is
# asserted, so the handler error is swallowed.
loop = asyncio.new_event_loop()
try:
    with contextlib.suppress(Exception):
        loop.run_until_complete(connections._lazy_pane_relay(object()))
finally:
    loop.close()
print(repr((after_register, {mod} in sys.modules, mint_after_register)))
""".format(mod=repr(_RELAY_MODULE))


@pytest.fixture(scope="module")
def child_observations(tmp_path_factory: pytest.TempPathFactory) -> tuple[bool, bool, bool]:
    """``(relay loaded after register, relay loaded after the lazy call, mint
    module loaded after register)`` from one child."""
    res = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _CHILD_PROGRAM],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: subprocess hard cap below half the pytest deadline
        cwd=tmp_path_factory.mktemp("lazy_import"),
    )
    assert res.returncode == 0, f"registering or calling the relay failed:\n{res.stderr}"
    observed = ast.literal_eval(res.stdout.strip())
    assert isinstance(observed, tuple) and len(observed) == 3, res.stdout
    return observed


def test_registering_connections_routes_does_not_import_the_relay_module(
    child_observations: tuple[bool, bool, bool],
) -> None:
    assert child_observations[0] is False, (
        f"{_RELAY_MODULE} was imported just by registering routes. The relay is "
        "default-off; its module graph must not load on the boot path. Keep the "
        "lazy handler (_lazy_pane_relay) and import the implementation only on the "
        "first request."
    )


def test_registering_connections_routes_does_not_import_the_mint_module(
    child_observations: tuple[bool, bool, bool],
) -> None:
    assert child_observations[2] is False, (
        "kiro_crew.dashboard.instance_pane_relay (the capability store and mint) was "
        "imported just by registering routes; keep the mint and renew handlers lazy."
    )


def test_connections_has_no_module_scope_import_of_the_relay_route() -> None:
    """Static guard: the relay-route module must not appear in a top-level import
    of ``connections.py`` (only inside the lazy handler function)."""
    tree = ast.parse(_CONNECTIONS_PY.read_text(encoding="utf-8"))
    for node in tree.body:  # module scope only
        if isinstance(node, ast.ImportFrom) and node.module == "kiro_crew.dashboard":
            names = {alias.name for alias in node.names}
            assert "instance_pane_relay_route" not in names, (
                "connections.py imports instance_pane_relay_route at module scope; "
                "that loads the relay allowlist on every boot. Import it inside "
                "_lazy_pane_relay instead."
            )
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert (
                    alias.name != _RELAY_MODULE
                ), "connections.py imports the relay route module at module scope."


def test_the_lazy_handler_imports_the_relay_on_call(
    child_observations: tuple[bool, bool, bool],
) -> None:
    """The lazy handler DOES import the implementation when invoked, so deferring
    the import does not break the relay -- it only moves the cost off boot."""
    assert (
        child_observations[1] is True
    ), "the lazy handler did not import the relay module when called"

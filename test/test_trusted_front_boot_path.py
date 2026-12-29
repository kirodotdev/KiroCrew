"""With the trusted front off, the dashboard chain loads and holds nothing of it.

The feature is off unless ``KIROCREW_TRUSTED_FRONT_MODE`` names a mode, so its module
must not be imported, and its layer must not be in the chain, on a default boot (the
repository's boot-path rule). The check runs in a fresh interpreter: this pytest
process has the module already, so an in-process ``sys.modules`` read would say
nothing. One child builds the chain twice, without the gate holder and with one.
"""

from __future__ import annotations

import ast
import subprocess
import sys

import pytest

pytestmark = pytest.mark.xdist_group(name="trusted_front_boot_path_child")

_MODULE = "kiro_crew.dashboard.trusted_front"

_CHILD_PROGRAM = """
import sys
from aiohttp import web
from kiro_crew.dashboard import server


@web.middleware
async def through(request, handler):
    return await handler(request)


def chain(app):
    server._install_dashboard_middlewares(
        app,
        deny_audit_middleware=through,
        host_canonical_redirect=through,
        host_validation_middleware=through,
        csrf_middleware=through,
        internal_secret="per-boot",
        port=25300,
        local_only=True,
        tailnet_trust=None,
        tailnet_host="",
        configured_host="127.0.0.1",
        dashboard_url="",
    )
    return [layer.__name__ for layer in app.middlewares]


off = chain(web.Application())
loaded_when_off = {mod} in sys.modules
held = web.Application()
held["trusted_front"] = object()
on = chain(held)
print(repr((
    loaded_when_off,
    "_trusted_front" in off,
    on.index("_trusted_front") - on.index("entry_gate_middleware"),
    [name for name in on if name != "_trusted_front"] == off,
)))
""".format(mod=repr(_MODULE))


@pytest.fixture(scope="module")
def observed(tmp_path_factory: pytest.TempPathFactory) -> tuple[bool, bool, int, bool]:
    """``(module loaded when off, layer in the chain when off, the layer's place
    after the entry gate when on, the rest of the chain unchanged)`` from one child."""
    done = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", _CHILD_PROGRAM],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,  # flake-ok: subprocess hard cap, far above the child's few seconds
        cwd=tmp_path_factory.mktemp("trusted_front_boot_path"),
    )
    assert done.returncode == 0, f"building the dashboard chain failed:\n{done.stderr}"
    seen = ast.literal_eval(done.stdout.strip().splitlines()[-1])
    assert isinstance(seen, tuple) and len(seen) == 4, done.stdout
    return seen


def test_a_chain_built_with_the_feature_off_does_not_import_the_module(observed) -> None:
    assert observed[0] is False


def test_a_chain_built_with_the_feature_off_has_no_trusted_front_layer(observed) -> None:
    assert observed[1] is False


def test_with_a_gate_holder_the_layer_sits_just_inside_the_entry_gate(observed) -> None:
    assert observed[2] == 1 and observed[3] is True

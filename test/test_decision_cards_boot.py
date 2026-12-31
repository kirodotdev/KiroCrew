"""With the ``decision_cards`` preview off, a gateway boot loads nothing of decision cards.

The check runs in a child process so no other test in this process can have imported a
module first: ``sys.modules`` there holds only what that one boot loaded. The tool list
half lives on the grouped listing probe in ``test_mcp_listing_import_budget.py``.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# One cold start, kept on the worker that runs the listing probes' cold starts.
pytestmark = pytest.mark.xdist_group(name="mcp_listing_import_budget")

_INNER = "KIROCREW_TEST_DECISION_CARDS_BOOT_INNER"
_STORE_MODULES = (
    "kiro_crew.dashboard.decision_cards",
    "kiro_crew.dashboard.handlers.decision_cards",
)
REPO = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.environ.get(_INNER) != "1", reason="runs only inside the child")
@pytest.mark.asyncio
async def test_inner_boot_with_the_preview_off(tmp_path, monkeypatch):
    import test_dashboard_server_startup_coverage as harness

    # conftest loads every module that binds an owner gate, this route module included
    # (``conftest_floor_facades``). Taken out again, the boot has to load it itself.
    from kiro_crew.dashboard import handlers

    monkeypatch.delitem(sys.modules, _STORE_MODULES[1], raising=False)
    monkeypatch.delattr(handlers, "decision_cards", raising=False)
    assert not [m for m in _STORE_MODULES if m in sys.modules], "loaded before the boot"
    runner, state, _spies = await harness._start_dashboard(tmp_path, monkeypatch)
    try:
        loaded = [m for m in _STORE_MODULES if m in sys.modules]
        assert loaded == [], f"the boot loaded {loaded} with the preview off"
        assert getattr(state, "_decision_card_store", None) is None
    finally:
        await runner.cleanup()
        await harness._cancel_stray_tasks()
        harness._release_process_handles(state)


def test_a_gateway_booted_with_the_preview_off_never_loads_the_store_module(tmp_path):
    env = {**os.environ, _INNER: "1", "PYTHONPATH": str(REPO / "src")}
    env.pop("PYTEST_XDIST_WORKER", None)
    child = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "-q",
            "--basetemp",
            str(tmp_path / "child"),
            f"test/{Path(__file__).name}::test_inner_boot_with_the_preview_off",
        ],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert child.returncode == 0, child.stdout[-4000:] + child.stderr[-2000:]
    assert "1 passed" in child.stdout

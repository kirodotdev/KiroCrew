"""With the ``decision_cards`` preview off, nothing of decision cards is loaded.

A gateway boot never loads the store module, and an MCP server answering ``tools/list``
never loads the Bot's decision card tools. Each check runs in a child process so no other
test in this process can have imported a module first: ``sys.modules`` there holds only
what that one boot or listing loaded.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

_INNER = "KIROCREW_TEST_DECISION_CARDS_BOOT_INNER"
_STORE_MODULES = (
    "kiro_crew.dashboard.decision_cards",
    "kiro_crew.dashboard.handlers.decision_cards",
)
#: What a Bot's tool list must not load with the preview off.
_TOOL_MODULES = ("kiro_crew.mcp_mate_decision_cards", *_STORE_MODULES)
_TOOL_NAMES = {"decision_card", "decision_card_withdraw", "decision_card_list"}
REPO = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(os.environ.get(_INNER) != "1", reason="runs only inside the child")
@pytest.mark.asyncio
async def test_inner_boot_with_the_preview_off(tmp_path, monkeypatch):
    import test_dashboard_server_startup_coverage as harness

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


@pytest.mark.parametrize("command", ["mcp-core", "mcp-mate"])
def test_a_tool_list_with_the_preview_off_loads_nothing_of_decision_cards(command, tmp_path):
    # The listing probe of the import budget test: the real server entry, stopped once
    # it has answered ``tools/list``, against a stub gateway on a loopback port.
    import test_mcp_listing_import_budget as budget

    server = budget._LoopbackServer(("127.0.0.1", 0), budget._Policy)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        frames, modules = budget._listed(command, tmp_path, server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=FALLBACK_TIMEOUT_SECS)
    assert [m for m in _TOOL_MODULES if m in modules] == []
    (listing,) = [frame for frame in frames if frame.get("id") == 2]
    assert _TOOL_NAMES.isdisjoint(t["name"] for t in listing["result"]["tools"])

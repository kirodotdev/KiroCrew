"""Which Crew servers report their calls in flight, in either Runtime Fabric position."""

from __future__ import annotations

from typing import Any

import pytest


@pytest.mark.parametrize(
    "module_name, entry_name, expected",
    [
        ("kiro_crew.mcp_core", "run_mcp_core_server", True),
        ("kiro_crew.mcp_cron", "run_mcp_server", False),
        ("kiro_crew.mcp_work", "run_mcp_server", False),
        ("kiro_crew.mcp_guide", "run_mcp_server", False),
        ("kiro_crew.mcp_panel", "run_mcp_server", False),
        ("kiro_crew.mcp_dashboard", "run_mcp_server", False),
        ("kiro_crew.mcp_mate", "run_mcp_server", False),
        ("kiro_crew.mcp_crew_log", "run_mcp_server", False),
        ("kiro_crew.mcp_debug", "run_mcp_server", False),
        ("kiro_crew.mcp_secrets", "run_mcp_server", False),
    ],
)
@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_only_kirocrew_core_reports_inflight_in_either_switch_position(
    module_name: str, entry_name: str, expected: bool, fabric: bool, monkeypatch, request
) -> None:
    """Opting in lowers the gateway's recycle ceiling under a running call, from
    ``HARD_WEDGE_CEILING_SECS`` (about 3 hours) to ``PROGRESS_WEDGE_CEILING_SECS``
    (900 s). With the runtime fabric on every shared Crew backend runs its calls off
    the tool thread (``offload_calls``), and still only ``kirocrew-core`` reports, as
    on main: a server that reported would have a call that stalls on a pool thread
    recycled after about 15 minutes, where main leaves it the hard ceiling."""
    import importlib

    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    module = importlib.import_module(module_name)
    captured: dict[str, Any] = {}
    monkeypatch.setattr(module, "run_mcp_stdio_loop", lambda *a, **k: captured.update(k))
    getattr(module, entry_name)()
    assert captured.get("reports_inflight", False) is expected


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_early_initialize_answer_reports_inflight_as_the_loop_does(
    request, monkeypatch, fabric
) -> None:
    """The answer a server gives before its loop starts (``_answer_early``) says what
    the loop says: in either switch position only ``kirocrew-core`` advertises the
    in-flight report, though both servers offload their calls with the fabric on."""
    from kiro_crew import mcp_core_tool_list, mcp_cron_tool_list, mcp_shared
    from kiro_crew import mcp_shared_listing as listing
    from kiro_crew.mcp_caller import INFLIGHT_CAPABILITY_KEY

    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    sent: list = []
    monkeypatch.setattr(mcp_shared, "respond", lambda _id, result, error=None: sent.append(result))
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    for server, want in ((mcp_core_tool_list.SERVER, True), (mcp_cron_tool_list.SERVER, False)):
        assert server.offload_calls, server.name
        sent.clear()
        assert listing._answer_early(server, listing.EarlyFrames(), init)
        experimental = sent[0]["capabilities"].get("experimental", {})
        assert (INFLIGHT_CAPABILITY_KEY in experimental) is want, server.name

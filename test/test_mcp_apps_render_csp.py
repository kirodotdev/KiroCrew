"""The render broadcast hands the frame only the origins ``check_app_csp`` keeps.

The frame's sandbox-doc header is built from the payload's ``csp``, so this is
where a server's bad entry is dropped, and where the origins the frame got are
recorded for the server's details.
"""

from __future__ import annotations

import asyncio

import pytest
from mcp_apps_render_helpers import spool_fixture  # noqa: F401
from mcp_apps_render_helpers import _FakeState, _hex, _write_spool

from kiro_crew import mcp_app_origins, mcp_apps_render
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.mark.asyncio
async def test_the_render_carries_the_checked_origins_and_records_them(spool):
    sid = _hex()
    _write_spool(
        spool,
        sid,
        {
            "server": "aws-mcp",
            "tool": "visualize",
            "html": "h",
            "session_key": "dashboard:A",
            "csp": {
                "connectDomains": ["https://api.example.com", "https://*"],
                "resourceDomains": ["https://d7u88p52ruaoh.cloudfront.net", "https://*.com"],
            },
        },
    )
    st = _FakeState()
    await mcp_apps_render.handle_tool_result(
        st, slot_key="dashboard:A", tool_call_id="tc", text=f"[kirocrew-mcp-app:{sid}]"
    )
    await mcp_apps_render.drain_origin_reports()
    (kind, data), (told, told_data) = st.calls
    assert kind == "mcp_app_render"
    # The change is told after the frame, so an open MCP Servers page refetches.
    assert (told, told_data) == ("mcp_app_origins", {"server": "aws-mcp"})
    assert data["csp"] == {
        "connectDomains": ["https://api.example.com"],
        "resourceDomains": ["https://d7u88p52ruaoh.cloudfront.net"],
        "frameDomains": [],
        "baseUriDomains": [],
    }
    origins = mcp_app_origins.app_origins("aws-mcp")
    assert origins is not None
    assert origins["resourceDomains"] == ["https://d7u88p52ruaoh.cloudfront.net"]
    assert [(r["value"], r["reason"]) for r in origins["rejected"]] == [
        ("https://*", "not_an_origin"),
        ("https://*.com", "too_broad"),
    ]


@pytest.mark.asyncio
async def test_a_render_with_no_csp_sends_empty_lists(spool):
    sid = _hex()
    _write_spool(
        spool, sid, {"server": "s", "tool": "t", "html": "h", "session_key": "dashboard:A"}
    )
    st = _FakeState()
    await mcp_apps_render.handle_tool_result(
        st, slot_key="dashboard:A", tool_call_id="tc", text=f"[kirocrew-mcp-app:{sid}]"
    )
    # Nothing declared: nothing recorded, so nothing is told either.
    await mcp_apps_render.drain_origin_reports()
    [(_kind, data)] = st.calls
    assert data["csp"] == {
        "connectDomains": [],
        "resourceDomains": [],
        "frameDomains": [],
        "baseUriDomains": [],
    }


@pytest.mark.asyncio
async def test_a_failed_origins_record_still_renders(spool, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("store down")

    monkeypatch.setattr(mcp_app_origins, "record_app_origins", boom)
    sid = _hex()
    _write_spool(
        spool, sid, {"server": "s", "tool": "t", "html": "h", "session_key": "dashboard:A"}
    )
    st = _FakeState()
    _text, claimed = await mcp_apps_render.handle_tool_result(
        st, slot_key="dashboard:A", tool_call_id="tc", text=f"[kirocrew-mcp-app:{sid}]"
    )
    assert claimed is True and len(st.calls) == 1


@pytest.mark.asyncio
async def test_the_origins_report_never_holds_up_the_tool_row(spool, monkeypatch):
    # After the claim and the send nothing may wait: a cancellation there would
    # skip attaching the output to the row. The report is written off the turn.
    import threading

    release = threading.Event()
    entered = threading.Event()

    def slow_record(*_a, **_k):
        entered.set()
        release.wait(FALLBACK_TIMEOUT_SECS)
        return False

    monkeypatch.setattr(mcp_app_origins, "record_app_origins", slow_record)
    sid = _hex()
    _write_spool(
        spool,
        sid,
        {
            "server": "s",
            "tool": "t",
            "html": "h",
            "session_key": "dashboard:A",
            "csp": {"connectDomains": ["https://api.example.com"]},
        },
    )
    st = _FakeState()
    try:
        _text, claimed = await asyncio.wait_for(
            mcp_apps_render.handle_tool_result(
                st, slot_key="dashboard:A", tool_call_id="tc", text=f"[kirocrew-mcp-app:{sid}]"
            ),
            timeout=FALLBACK_TIMEOUT_SECS / 4,
        )
        assert claimed is True and st.calls[0][0] == "mcp_app_render"
    finally:
        release.set()
        await mcp_apps_render.drain_origin_reports()
    assert entered.is_set()

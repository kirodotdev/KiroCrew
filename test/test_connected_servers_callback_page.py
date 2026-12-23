"""The page the connected-server connect callback answers (``connected_servers_callback_page``)."""

from __future__ import annotations

import base64
import hashlib
import re

import pytest

from kiro_crew.dashboard.handlers import connected_servers_callback_page as page


@pytest.mark.parametrize("kind", ["connected", "denied", "failed", "stale"])
def test_each_outcome_names_itself_and_the_product(kind: str) -> None:
    text = page.render(kind, "Acme Crews", "Acme Desk")
    assert f"data-kind='{kind}'" in text
    assert "Acme Desk" in text
    assert "prefers-color-scheme:dark" in text


def test_the_server_name_is_escaped() -> None:
    text = page.render("connected", "<img src=x onerror=alert(1)>", "Kiro Crew")
    assert "<img src=x" not in text
    assert "&lt;img src=x onerror=alert(1)&gt;" in text


def test_only_a_connected_tab_closes_itself() -> None:
    assert "window.close" in page.render("connected", "Acme Crews")
    for kind in ("denied", "failed", "stale"):
        assert "<script>" not in page.render(kind, "Acme Crews")


def test_a_missing_server_name_reads_as_the_server() -> None:
    assert "Connected to the server" in page.render("connected", "  ")


@pytest.mark.asyncio
async def test_the_policy_admits_exactly_the_pages_own_script() -> None:
    resp = await page.callback_page(
        "connected", "Acme Crews", headers={"Cache-Control": "no-store"}
    )
    script = re.search(r"<script>(.*?)</script>", resp.text, re.S)
    assert script is not None
    digest = base64.b64encode(hashlib.sha256(script.group(1).encode()).digest()).decode()
    csp = resp.headers["Content-Security-Policy"]
    assert f"'sha256-{digest}'" in csp and "default-src 'none'" in csp
    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    stale = await page.callback_page("stale", status=400, headers={})
    assert stale.status == 400 and "script-src" not in stale.headers["Content-Security-Policy"]

"""A KAS spawn records no kiro-cli client-origin notice.

kiro-cli releases older than 3.4.0 ship a KAS that sends the Kiro service another
client's name, which matters only to kiro-cli's relay. KAS runs only Kiro Crew's own
pinned engine (``acp/kas_route.py``) and never kiro-cli, so a
spawn leaves the notice empty and the session carries no notice.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.acp import client as client_mod
from kiro_crew.acp import kas_bundle as kas_bundle_install
from kiro_crew.acp.harness import kas as kas_harness
from kiro_crew.acp.harness.base import SpawnContext


def _ctx(tmp_path):
    return SpawnContext(agent="a", work_dir=str(tmp_path), model=None, environ={}, home=tmp_path)


@pytest.mark.asyncio
async def test_a_kas_spawn_records_no_kiro_cli_notice(monkeypatch, tmp_path):
    async def _no_kiro_cli(*_a, **_k):
        raise AssertionError("a KAS spawn resolved kiro-cli")

    bundle = SimpleNamespace(
        version="0.66.117", node_version="22", node_bin=tmp_path / "node", acp_server=tmp_path / "s"
    )
    monkeypatch.setattr(kas_bundle_install, "installed_bundle", lambda: bundle)
    monkeypatch.setattr(client_mod, "_resolve_kiro_bin_for_spawn", _no_kiro_cli)
    harness = kas_harness.KasHarness()
    await harness.resolve_spawn(_ctx(tmp_path))
    assert harness.client_origin_notice == ""
    handle = SimpleNamespace()
    harness.record_session_projection(handle, None, "a")
    assert handle.kas_client_origin_notice == ""

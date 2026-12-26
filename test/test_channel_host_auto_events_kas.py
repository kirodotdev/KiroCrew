"""The auto MCP-events shim for a Bot on Kiro Agent: a harness that speaks MCP events
still gets the shim, since Crew configures no subscription on it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_channel_host_auto_events import _provider, _reconciled, _sessions

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS
from kiro_crew.channel_host import auto_detect


@pytest.fixture(autouse=True)
def _fresh_cache() -> Any:
    auto_detect.reset_cache()
    yield
    auto_detect.reset_cache()


@pytest.mark.parametrize(
    "provider_version, installed",
    [
        ("0.66.179", "0.66.179"),  # a live Bot on Crew's KAS
        (None, "0.66.179"),  # a cold Bot after a restart: no provider yet
        ("0.66.168", "0.66.168"),  # an engine without MCP events
    ],
)
@pytest.mark.asyncio
async def test_a_kas_bot_gets_the_shim(
    monkeypatch: Any, tmp_path: Path, provider_version: str | None, installed: str
) -> None:
    import kiro_crew.agent_sdk.kas_engine as kas_engine
    import kiro_crew.members as members

    monkeypatch.setattr(kas_engine, "bundle_engine_version", lambda: installed)
    monkeypatch.setattr(members, "select_provider_backend", lambda *a, **k: ACP_BACKEND_KAS)
    provider = (
        None
        if provider_version is None
        else _provider(ACP_BACKEND_KAS, kas_bundle_engine_version=provider_version)
    )
    # The first two speak MCP events and still get the shim.
    harness = auto_detect.session_harness_events(_sessions(provider), "dashboard:bot")
    assert harness is not None and harness.native is (installed != "0.66.168")
    assert await _reconciled(monkeypatch, tmp_path, provider=provider) == 1

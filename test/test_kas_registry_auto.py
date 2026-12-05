"""Registry mode needs no setting: Crew finds out from the engine that the profile enforces one.

With ``agent.mcp_registry_mode`` unset, a KAS session the engine filters under an
MCP registry binds the loopback site and starts once more with Crew's servers as
registry pointers; the next gateway start binds the site at boot. A host whose
profile has no registry is not touched, and a port someone else holds fails loudly.
"""

from __future__ import annotations

import socket
from types import SimpleNamespace

import pytest

from kiro_crew import kas_registry_loopback as reg
from kiro_crew.acp import mcp_reattempt
from kiro_crew.acp.mcp_reattempt import RegistryFilterRefusal, retried_over_loopback
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.dashboard import registry_loopback_boot as boot
from kiro_crew.dashboard import registry_loopback_site as site

pytestmark = pytest.mark.xdist_group(name="kas_registry_loopback_live")


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch, tmp_path):
    reg._reset_for_tests()
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()
    _floor_monkeypatch.setattr(reg, "LOOPBACK_PORT", port)
    _floor_monkeypatch.setattr(reg.platform_compat, "IS_WINDOWS", False)
    _floor_monkeypatch.setattr(reg, "_marker_path", lambda: tmp_path / reg.GOVERNED_MARKER)
    yield port
    reg._reset_for_tests()


class _Runtime:
    pid = 4242

    def __init__(self, refuse_first: bool):
        self.refuse_first = refuse_first
        self.starts: list[bool] = []

    @retried_over_loopback
    async def create_session(self, **_kw):
        # What the harness asks before it marks Crew's servers.
        marked = reg.marks_pointers("0.66.117", relay=False)
        self.starts.append(marked)
        if self.refuse_first and not marked:
            raise RegistryFilterRefusal("kirocrew-core: filtered by this account's MCP registry")
        return "handle"


def _unset() -> SimpleNamespace:
    return SimpleNamespace(agent=SimpleNamespace(mcp_registry_mode=False))


@pytest.mark.asyncio
async def test_a_registry_with_the_setting_unset_turns_on_by_itself():
    rt = _Runtime(refuse_first=True)
    try:
        assert await rt.create_session() == "handle"
        # Refused unmarked, then started once more with the site up and pointers marked.
        assert rt.starts == [False, True]
        assert reg.host_is_registry_governed() and reg.remembered_governed()
    finally:
        await site.stop()
    # The next gateway start binds the site at boot, with the setting still unset.
    await boot.start_if_declared(_unset())
    try:
        assert reg.host_is_registry_governed()
    finally:
        await site.stop()


@pytest.mark.asyncio
async def test_no_registry_changes_nothing():
    rt = _Runtime(refuse_first=False)
    assert await rt.create_session() == "handle"
    assert rt.starts == [False]
    await boot.start_if_declared(_unset())
    assert not reg.host_is_registry_governed()
    assert not reg.remembered_governed()
    # Nothing listens on the port.
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", reg.LOOPBACK_PORT))


@pytest.mark.asyncio
async def test_a_busy_port_fails_loudly_and_marks_nothing(_clean):
    squatter = socket.socket()
    squatter.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    squatter.bind(("127.0.0.1", _clean))
    squatter.listen(1)
    rt = _Runtime(refuse_first=True)
    try:
        with pytest.raises(AcpRuntimeError) as info:
            await rt.create_session()
        assert not isinstance(info.value, RegistryFilterRefusal)
        assert f"127.0.0.1:{_clean}" in str(info.value) and "is held by" in str(info.value)
        assert rt.starts == [False]
        assert not reg.marks_pointers("0.66.117", relay=False)
        assert not reg.remembered_governed()
    finally:
        squatter.close()
        await site.stop()


@pytest.mark.asyncio
async def test_a_refusal_after_the_site_is_up_is_not_retried_again():
    calls = []

    class _Stubborn:
        pid = 1

        @retried_over_loopback
        async def create_session(self, **_kw):
            calls.append(1)
            raise RegistryFilterRefusal("still filtered")

    with pytest.raises(RegistryFilterRefusal):
        await _Stubborn().create_session()
    await site.stop()
    # One start, one retry: never a loop.
    assert len(calls) == 2


def test_the_refusal_is_a_loopback_retry():
    assert issubclass(RegistryFilterRefusal, mcp_reattempt.LoopbackRetry)
    assert issubclass(mcp_reattempt.SandboxRuleRefusal, mcp_reattempt.LoopbackRetry)

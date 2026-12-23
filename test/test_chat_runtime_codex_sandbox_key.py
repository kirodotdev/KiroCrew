"""A codex process that chats share is keyed on ``agent.codex_external_sandbox``.

Codex is told at spawn whether to offer the ``external-sandbox`` mode, so a chat that
starts after the setting changed never joins a process started with the other value.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider, make_placement
from test_chat_runtime_sharing import spawner
from test_chat_runtime_sharing_cleanup import _PlacedRuntime

from kiro_crew.acp_backends import ACP_BACKEND_CODEX, ACP_BACKENDS_CHAT_RUNTIME_SHARING
from kiro_crew.providers import chat_share
from kiro_crew.runtime_ownership import RuntimeOwnership
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership


@pytest.fixture(autouse=True, params=[False, True], ids=["off", "fabric-on"])
def _own_table(request, _floor_monkeypatch):
    if not request.param:
        _floor_monkeypatch.setattr(chat_share, "RUNTIME_OWNERSHIP", RuntimeOwnership())
        return
    request.getfixturevalue("runtime_fabric_on")
    table = FabricRuntimeOwnership()
    # The fabric's placement takes its leases on ``runtime_ownership.table()``.
    _floor_monkeypatch.setattr("kiro_crew.runtime_ownership.table", lambda: table)


def _set(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(chat_share, "codex_external_sandbox_enabled", lambda: enabled)


def _placement(**overrides):
    """A codex placement whose other re-read inputs hold still."""
    p = make_placement(
        provider=_PlacementProvider(backend=ACP_BACKEND_CODEX),
        codex_external_sandbox=chat_share._codex_external_sandbox_for(ACP_BACKEND_CODEX),
        **overrides,
    )

    async def read():
        return "gen-1", "acct-A", "auto", False, *p._read_backend_settings()

    p._read_confirmation = read
    return p


@pytest.mark.parametrize("before", [True, False])
def test_a_changed_setting_gives_the_next_chat_its_own_process(monkeypatch, before):
    """And an unchanged one still shares, on either side of the change."""
    first, second = _PlacedRuntime(pid=1), _PlacedRuntime(pid=2)
    spawn = spawner(first, second)

    async def scenario():
        out = []
        for n, enabled in enumerate((before, before, not before, not before)):
            _set(monkeypatch, enabled)
            out.append(await _placement(session_key=f"dashboard:chat-{n}-1").place(spawn))
        return out

    assert asyncio.run(scenario()) == [first, first, second, second]


@pytest.mark.parametrize("before", [True, False])
def test_a_change_during_placement_drops_that_process(monkeypatch, before):
    stale, fresh = _PlacedRuntime(pid=1), _PlacedRuntime(pid=2)
    _set(monkeypatch, before)
    p = _placement()
    _set(monkeypatch, not before)
    assert asyncio.run(p.place(spawner(stale, fresh))) is fresh
    assert stale.kills == ["chat runtime sharing: placement moved before confirm"]
    assert p.key.codex_external_sandbox is not before
    assert p.spawn_codex_external_sandbox() is not before


def test_a_founding_spawn_gets_the_value_it_was_keyed_on(monkeypatch):
    """Off and on again during the spawn: the process must still be what its key says."""
    _set(monkeypatch, True)
    p = _placement()
    given = []

    async def spawn():
        _set(monkeypatch, False)
        given.append(p.spawn_codex_external_sandbox())
        _set(monkeypatch, True)
        return _PlacedRuntime(pid=1)

    asyncio.run(p.place(spawn))
    assert given == [p.key.codex_external_sandbox] == [True]
    p.joinable = False
    assert p.spawn_codex_external_sandbox() is None


def test_only_codex_keys_hold_the_setting(monkeypatch):
    _set(monkeypatch, True)
    read = {b: chat_share._codex_external_sandbox_for(b) for b in ACP_BACKENDS_CHAT_RUNTIME_SHARING}
    assert read == {b: b == ACP_BACKEND_CODEX for b in read}

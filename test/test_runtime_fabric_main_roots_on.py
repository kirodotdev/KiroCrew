"""Main's rules on granted work folders and on prewarming, with the Runtime Fabric on.

Work folders: a conversation keeps the folder it was admitted with. Dropping another
folder of its grant changes nothing for it, dropping its own refuses it, and a folder
granted later never widens it. It keeps an engine of its own throughout.

Prewarming: gatewayd warms only what a session can attach to. A per-chat copy on the
HTTP front is a private connection, so it is never counted, and once no pooled key is
left the pins of the backends warmed before are released.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_gatewayd_more_coverage import _fake_pool, _FakeWriter, _register_frame, _ScriptedReader

from kiro_crew import session_mounts
from kiro_crew.acp.chat_runtime_sharing_fabric import chat_sharing_ineligible_reason
from kiro_crew.acp.types import ACP_BACKEND_KAS
from kiro_crew.mcp_gateway import connection_fabric, gatewayd, hazards
from kiro_crew.mcp_gateway.daemon.warm_pool import _Prewarmer
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.mcp_gateway.prewarm import HotKeyStore

pytestmark = [
    pytest.mark.usefixtures("runtime_fabric_on"),
    pytest.mark.xdist_group("mcp_gateway"),
]

KEY = "dashboard:resp-1790000000"


# -- granted work folders ----------------------------------------------------------


@pytest.fixture
def roots(tmp_path_factory) -> tuple[str, str, str]:
    base = os.path.realpath(tmp_path_factory.mktemp("roots"))
    made = tuple(os.path.join(base, name) for name in ("current", "other", "later"))
    for root in made:
        os.makedirs(os.path.join(root, "repo"))
    return made  # type: ignore[return-value]


@pytest.fixture
def kept(roots):
    """A conversation admitted in ``current/repo`` under a grant of two folders."""
    current, other, _later = roots
    workspace = session_mounts.check_workspace(os.path.join(current, "repo"), [current, other])
    session_mounts.bind(KEY, workspace)
    yield workspace
    session_mounts.unbind(KEY)


def _own_engine() -> bool:
    reason = chat_sharing_ineligible_reason(
        session_key=KEY,
        memory_mode="persistent",
        sharing_enabled=True,
        backend=ACP_BACKEND_KAS,
        member_context=None,
        remote_workspace=False,
        kas_engine_ready=True,
        member_scope_known=True,
        harness_enabled=True,
    )
    return reason == "session_workspace"


def test_dropping_a_folder_it_does_not_use_refuses_nothing(roots, kept):
    current, other, _later = roots
    now = session_mounts.recheck(kept, [current])
    assert now.workdir == kept.workdir
    assert now.roots == (current,), "the dropped folder is gone from what it may use"
    session_mounts.unbind(KEY)
    session_mounts.bind(KEY, now)
    assert _own_engine()


def test_dropping_the_folder_it_runs_in_refuses_the_turn(roots, kept):
    _current, other, _later = roots
    for left in ([other], []):
        with pytest.raises(session_mounts.WorkspaceRefused) as refused:
            session_mounts.recheck(kept, left)
        assert refused.value.code == "workspace_not_granted"


def test_a_folder_granted_later_never_widens_an_old_conversation(roots, kept):
    current, other, later = roots
    now = session_mounts.recheck(kept, [current, other, later])
    assert set(now.roots) == {current, other}
    with pytest.raises(session_mounts.WorkspaceRefused) as refused:
        session_mounts.recheck(kept, [later])
    assert refused.value.code == "workspace_not_granted"


# -- prewarming --------------------------------------------------------------------


@pytest.fixture
def daemon(monkeypatch, tmp_path):
    """gatewayd's connection index and hazard ledger, empty and its own."""
    monkeypatch.setattr(hazards, "_sink", hazards.HazardLedger(hazards.ledger_path(tmp_path)))
    gatewayd._CONN_INDEX.clear()
    gatewayd._STUB_PROBES.clear()
    yield
    gatewayd._CONN_INDEX.clear()
    gatewayd._STUB_PROBES.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("per_chat", [True, False], ids=["per-chat-copy", "shared"])
async def test_only_a_shared_front_session_is_counted_for_prewarming(
    daemon, monkeypatch, tmp_path, per_chat
):
    """A front session of a per-chat server has its own backend whatever its register
    asks for, so a backend warmed for that key would never be attached to."""
    store = HotKeyStore(tmp_path / "hot-keys.json")
    virtual = SimpleNamespace(per_chat=object() if per_chat else None)
    monkeypatch.setattr(
        connection_fabric,
        "virtual_conn",
        lambda _register, uuid, key, _virtual, facade: facade._StubConn(
            uuid, [4242], key.human_readable(), None
        ),
    )
    await gatewayd._handle_connection(
        _ScriptedReader(_register_frame(poolable=True)),
        _FakeWriter(),
        _fake_pool(),
        lambda key: ("demo-mcp-server", [], {}, key.work_dir),
        Path("/tmp/p-main-gatewayd.sock"),
        store,
        virtual=virtual,
    )
    counted = [r["server_name"] for r in store.top_register_payloads(5)]
    assert counted == ([] if per_chat else ["demo-mcp"])


@pytest.mark.asyncio
async def test_the_pins_go_when_the_last_pooled_key_does(daemon, tmp_path):
    """Two warmed keys, first one retreats to private copies and then the other: the
    first pass keeps the key still pooled, the last one keeps nothing."""
    store = HotKeyStore(tmp_path / "hot-keys.json")
    keys: dict[str, PoolKey] = {}
    backends: dict[str, Any] = {}
    for name in ("one", "two"):
        register = _register_frame(server_name=name, command_args_hash=name)
        store.record(register)
        keys[name] = PoolKey.from_register(register)
        backends[name] = SimpleNamespace(pinned=True)

    async def snapshot() -> list[tuple[PoolKey, Any]]:
        return [(keys[n], backends[n]) for n in keys]

    warmed: list[str] = []

    class _Queue:
        """The spawn gate: empty when the pass starts, busy when it would warm a key,
        so a pass that has something to warm stands down there and starts nothing."""

        reads = 0

        @property
        def queued(self) -> int:
            self.reads += 1
            if self.reads > 1:
                warmed.append("asked")
                return 1
            return 0

    pool: Any = SimpleNamespace(snapshot=snapshot, unreserve=lambda _key: None)
    resolver: Any = None  # the gate stands every warm down before a resolve

    def retreat(name: str) -> None:
        key = keys[name]
        launch = hazards.launch_identity(
            key.command_args_hash, key.effective_env_hash, key.binary_version
        )
        hazards.record_observed(name, hazards.HAZARD_SINGLE_PAGE_BROWSER, launch)

    async def run_pass() -> None:
        admission: Any = SimpleNamespace(gate=_Queue())
        await _Prewarmer(pool, resolver, admission, store, 5).run_pass()

    retreat("one")
    await run_pass()
    assert (backends["one"].pinned, backends["two"].pinned) == (False, True)
    assert warmed, "the pooled key is still offered to the warm pass"
    warmed.clear()
    retreat("two")
    await run_pass()
    assert (backends["one"].pinned, backends["two"].pinned) == (False, False)
    assert warmed == [], "a private launch is never warmed"

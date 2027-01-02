"""Rows of the Runtime Fabric findings table that needed no code: the answer they settled on.

Each was read as a defect and turned out right, or was decided as it is. One test per row
holds the answer, so a later change that breaks it fails here by the row's number.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import os
from types import SimpleNamespace
from typing import Any

import pytest
from chat_runtime_sharing_helpers import _PlacementProvider
from chat_test_helpers import _make_state
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)
from shared_crew_gate import shared_crew  # noqa: F401
from shared_crew_host_isolation import host_isolation  # noqa: F401

from kiro_crew import sandbox_cgroup, sandbox_slice, session_hibernate, session_idle_clock
from kiro_crew.acp import chat_runtime_sharing, chat_runtime_sharing_fabric
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_CODEX, ACP_BACKEND_KAS
from kiro_crew.mcp_gateway import (
    backend_record,
    claim,
    crew_placement,
    gatewayd_fabric,
    hazards,
    http_front,
    http_front_carry,
    http_listener,
    prewarm,
    session_confinement,
)
from kiro_crew.mcp_gateway.pool import PoolKey
from kiro_crew.messaging.link import telemetry_channel_of
from kiro_crew.providers import chat_share_fabric

_GIB = 1024**3

#: Keys ``telemetry_channel_of`` does not recognise, each a session Crew starts itself.
_OTHER_KEYS = [
    "meetings-meetings-note-taker-m1",
    "memory-consolidation:member-bot-1:0a1b2c",
    "wf-unpooled:wf_000002:0",
]


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request, monkeypatch) -> bool:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if request.param else "0")
    return request.param


# Row 22: whether a server is shared is decided in several places, with one answer.


def _register(poolable: bool) -> dict[str, Any]:
    return {
        "server_name": "fetch",
        "command_args_hash": "a" * 64,
        "effective_env_hash": "b" * 64,
        "work_dir": "/work",
        "os_uid": 1000,
        "binary_version": "1",
        "poolable": poolable,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("poolable", [True, False])
@pytest.mark.parametrize(
    "seen", ["", hazards.HAZARD_UNROUTABLE_SERVER_REQUEST, hazards.HAZARD_ROOTS_REQUESTED]
)
async def test_rf_row_22_the_front_and_the_daemon_agree_on_who_is_shared(
    runtime_fabric_on, monkeypatch, tmp_path, poolable, seen
):
    """The front's per-chat rule, its backend question and the daemon's pre-warm read one
    register alike, whatever hazard is on record for its launch."""
    monkeypatch.setattr(hazards, "_sink", None)
    hazards.install_sink(tmp_path)
    register = _register(poolable)
    key = PoolKey.from_register(register)
    if seen:
        identity = hazards.launch_identity(
            key.command_args_hash, key.effective_env_hash, key.binary_version
        )
        assert hazards.record_observed(key.server_name, seen, identity)

    probes: dict[str, Any] = {}

    async def start(handle, handed, backend_up, retreated, attested, startable):
        probes.update(backend_up=backend_up, retreated=retreated)

    async def no_carry(path):
        return None

    monkeypatch.setattr(http_front, "start", start)
    monkeypatch.setattr(http_front_carry, "open_sessions", no_carry)
    monkeypatch.setattr(http_listener, "adopt_handed", lambda fd: object())
    monkeypatch.setattr(backend_record, "set_target", lambda *a: None)
    monkeypatch.setattr(gatewayd_fabric.platform_compat, "raise_nofile_soft_limit", lambda *a: None)
    monkeypatch.setitem(http_front._STATE, "stopping", False)
    pool = SimpleNamespace(shared_backend_up=lambda key: True)
    await gatewayd_fabric.start_front(
        None, 3, tmp_path / "gw.sock", pool, logging.getLogger("test")
    )
    monkeypatch.setitem(http_front._STATE, "retreated", probes["retreated"])

    shared = poolable and seen != hazards.HAZARD_UNROUTABLE_SERVER_REQUEST
    assert prewarm._pooled(register) is shared
    assert http_front._kept_per_chat(register) is not shared
    assert probes["backend_up"](register) is shared


# Rows 30 and 41: every session Crew starts is in the one pool.


def _refusal(session_key: str, fabric: bool) -> str:
    """The answer of the module the placement asks in this switch position."""
    rule = chat_runtime_sharing_fabric if fabric else chat_runtime_sharing
    return rule.chat_sharing_ineligible_reason(
        session_key=session_key,
        memory_mode="persistent",
        sharing_enabled=True,
        backend=ACP_BACKEND_KAS,
        member_context=False,
        kas_engine_ready=True,
        harness_enabled=True,
    )


@pytest.mark.parametrize("session_key", _OTHER_KEYS)
def test_rf_row_30_a_session_of_no_named_origin_is_in_the_pool_on_purpose(fabric, session_key):
    assert telemetry_channel_of(session_key) == "other"
    assert _refusal(session_key, fabric) == ("" if fabric else "origin_not_dashboard")


class _KeyedProvider(_PlacementProvider):
    def __init__(self, key: str) -> None:
        super().__init__(backend=ACP_BACKEND_KAS)
        self._key = key
        self.owning_app = ""

    def _owning_session_key(self) -> str:
        return self._key


def _engine_key(monkeypatch, session_key: str) -> Any:
    """The key of the engine *session_key* is placed on, its record read from disk."""
    cfg = SimpleNamespace(
        dashboard=SimpleNamespace(feature_previews={}),
        agent=SimpleNamespace(chat_runtime_sharing_max_sessions=64),
    )
    with monkeypatch.context() as m:
        m.setattr("kiro_crew.config.live.snapshot", lambda: cfg)
        m.setattr(chat_share_fabric, "kas_chat_sharing_ready", lambda *a, **k: True)
        m.setattr(chat_share_fabric, "agent_spawns_native_subagents", lambda *a, **k: False)
        placement = asyncio.run(
            chat_share_fabric.resolve_chat_share(
                _KeyedProvider(session_key),
                work_dir="/w",
                agent="kirocrew-worker",
                sandbox_mode="auto",
                extra_env={},
                mcp_gateway_overlay=None,
                mcp_gateway_socket=None,
                configured_model="",
                launch_agent="",
                remote_workspace=False,
            )
        )
    assert placement is not None
    return placement.key


@pytest.mark.usefixtures("shared_crew", "runtime_fabric_on")
@pytest.mark.parametrize("session_key", ["dashboard:chat-9-1790000009", "cron:job1", *_OTHER_KEYS])
def test_rf_row_41_a_worker_or_cron_with_no_creator_on_record_joins_the_pool(
    monkeypatch, session_key
):
    """After a restart nothing says who created it. Its engine is a person's chat's."""
    key = _engine_key(monkeypatch, session_key)
    assert key.trust_scope == ("pool", "", "")
    assert key == _engine_key(monkeypatch, "dashboard:chat-1-1790000000")


def test_rf_row_41_off_a_worker_shares_with_no_other_session(monkeypatch):
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    key = "dashboard:chat-9-1790000009"
    assert chat_runtime_sharing.share_tree_root_of(key) == key


# Row 47: a worker another session opened carries no person's name.


@pytest.mark.usefixtures("host_isolation")
def test_rf_row_47_a_session_create_worker_names_no_person(fabric, tmp_path, monkeypatch):
    from kiro_crew.dashboard import session_control as sc
    from kiro_crew.shared_crew import attribution
    from kiro_crew.shared_crew.owner import owner_principal

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    caller = _slot(state, "chat-conductor")
    created = asyncio.run(sc.create_session(state, caller_session_key=_key(caller)))
    child = state.get_slot(created["target"])
    assert child is not None and child._created_by
    assert attribution.slot_attribution(child) is None
    creator = attribution.public_attribution_of_slot(child)["creator"]
    assert creator["kind"] == "unknown" and creator["id"] != owner_principal().id


# Row 67: whether a session is confined is one judgement, asked in several places.


@pytest.mark.parametrize("backend", [ACP_BACKEND_KAS, ACP_BACKEND_CODEX, ACP_BACKEND_CLAUDE])
@pytest.mark.parametrize("tier", ["off", "auto", "standard", "strict", "cc"])
@pytest.mark.parametrize("floor", [None, "strict"])
def test_rf_row_67_every_place_gives_one_answer_on_confinement(
    fabric, monkeypatch, backend, tier, floor
):
    import kiro_crew.sandbox as sandbox_facade
    import kiro_crew.sandbox_spawn as spawn

    monkeypatch.setattr(sandbox_facade, "_governance_sandbox_floor", lambda: floor)
    monkeypatch.setattr(spawn, "credential_mask_applies", lambda mode: mode != "off")
    confined = not session_confinement.uses_shared_backends(backend, tier)

    runtime = SimpleNamespace(_acp_backend=backend, _extra_env={}, _spawn_sandbox_tier=tier)
    assert crew_placement.session_confined(runtime) is confined
    frame = claim.build_claim_frame(
        os.getpid(), "dashboard:chat-1", "", acp_backend=backend, sandbox_mode=tier
    )
    assert frame.get("confined", False) is confined


# Row 92: no session leaves its engine later than main would end it.


@pytest.mark.parametrize("limit", [0, 30, 600, 3600, 86_400])
@pytest.mark.parametrize("resident", [False, True])
def test_rf_row_92_the_idle_time_is_never_longer_than_mains(fabric, monkeypatch, limit, resident):
    monkeypatch.setattr(session_hibernate, "keeps_resident", lambda *a: resident)
    for backend, key, app, automated, shared in itertools.product(
        (ACP_BACKEND_KAS, ACP_BACKEND_CLAUDE),
        ("dashboard:chat-1", "subagent:chat-1:a"),
        ("", "notes"),
        (False, True),
        (False, True),
    ):
        client = SimpleNamespace(backend=backend, _shared_runtime=shared)
        session = SimpleNamespace(
            provider=SimpleNamespace(_client=client, owning_app=app),
            last_turn_automated=automated,
            last_used=0.0,
        )
        case = (backend, key, app, automated, shared)
        own = session_idle_clock.hibernate_limit(session, limit, key=key)
        swept = session_hibernate.limit_for(SimpleNamespace(), key, session, limit)
        assert own <= limit and swept <= limit, case
        if not fabric or resident:
            assert swept == limit, case


# Row 39: with the fabric on the agents' lines leave a small host room; off, main's lines.


@pytest.mark.skipif(not hasattr(os, "sysconf"), reason="the lines are read from os.sysconf")
@pytest.mark.parametrize("ram_gib", [4, 8, 12, 15, 32, 64])
def test_rf_row_39_a_small_host_keeps_room_outside_the_agents(fabric, monkeypatch, ram_gib):
    pages = {"SC_PHYS_PAGES": ram_gib * _GIB // 4096, "SC_PAGE_SIZE": 4096}
    real = os.sysconf
    monkeypatch.setattr(os, "sysconf", lambda n: pages[n] if n in pages else real(n))
    total = ram_gib * 1024
    slice_mb = sandbox_slice._default_max_total_memory_mb()
    scope_mb = sandbox_cgroup._default_max_memory_mb()
    main_slice, main_scope = int(total * 0.80), int(total * 0.65)
    if not fabric:
        assert (slice_mb, scope_mb) == (main_slice, main_scope)
        return
    room = sandbox_cgroup._CGROUP_HOST_ROOM_MB
    assert scope_mb <= slice_mb <= main_slice
    # Half the RAM is the least the agents get, on a host too small for the whole room.
    assert total - slice_mb >= min(room, total // 2)
    if ram_gib >= 15:
        assert (slice_mb, scope_mb) == (main_slice, main_scope)

"""With the runtime fabric off, a stored ``chat_runtime_sharing`` preview runs main's rules.

Each table below is main's answer, printed by running main (MAIN_BASE) over the
same inputs; the head with the switch off must answer the same. A head that ignores
the stored preview, reads a cap of 0 as no cap, or refuses on ``member_scope_known``
turns them red.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from kiro_crew.acp import chat_runtime_sharing as crs

#: MAIN_BASE value: the table probe below, run on main.
MAIN = json.loads(
    '{"cap": [[true, -1, 1], [true, 0, 1], [true, 1, 1], [true, 8, 8], [true, 64, '
    "64], [true, 100, 100], [false, -1, 1], [false, 0, 1], [false, 1, 1], [false, 8, "
    '1], [false, 64, 1], [false, 100, 1]], "engine": [[null, false], ["0.66.103", '
    'false], ["0.66.104", true], ["0.66.117", true], ["1.0.0", true], ["garbage", '
    'false]], "key": {"acp_backend": "kas", "agent": "", "agent_env": [], '
    '"codex_external_sandbox": false, "extra_env": [], "forward_ssh_auth_sock": false, "harness_pin": "", '
    '"kas_telemetry": true, "launch_agent": "", "mcp_gateway_overlay": "", '
    '"mcp_gateway_socket": "", "member_id": "", "memory_mode": "persistent", '
    '"memory_store": "", "model": "", "reasoning_effort": "", "sandbox_mode": "auto",'
    ' "spawn_identity": "", "spawn_sandbox_mode": "", "spec_generation": "", '
    '"tool_search": [], "tool_surface_pinned": false, "tree_root": '
    '"dashboard:chat-1", "work_dir": "/w"}, "key_fields": ["work_dir", "agent", '
    '"model", "sandbox_mode", "spawn_sandbox_mode", "extra_env", "acp_backend", '
    '"tool_search", "memory_mode", "mcp_gateway_overlay", "mcp_gateway_socket", '
    '"reasoning_effort", "spawn_identity", "spec_generation", '
    '"forward_ssh_auth_sock", "launch_agent", "harness_pin", "agent_env", '
    '"kas_telemetry", "codex_external_sandbox", "tree_root", "member_id", "memory_store", '
    '"tool_surface_pinned"], "min_engine": [0, 66, 104], "reason": {"backend": '
    '["backend_not_chat_shareable", false], "env": ["backend_not_chat_shareable", '
    'false], "harness": ["backend_not_chat_shareable", false], "kas_engine": '
    '["kas_engine_not_shareable", false], "member": ["backend_not_chat_shareable", '
    'false], "member_root": ["backend_not_chat_shareable", false], "memory": '
    '["backend_not_chat_shareable", false], "ok": ["backend_not_chat_shareable", '
    'false], "origin cron:nightly-digest": ["backend_not_chat_shareable", false], '
    '"origin dashboard:chat-1-1790000000": ["backend_not_chat_shareable", false], '
    '"origin myapp-agent-1": ["backend_not_chat_shareable", false], "origin '
    'slack:C1:1700000000.1": ["backend_not_chat_shareable", false], "origin '
    'wf:run-1:1": ["backend_not_chat_shareable", false], "origin+member_root '
    'cron:nightly-digest": ["backend_not_chat_shareable", false], "origin+member_root'
    ' dashboard:chat-1-1790000000": ["backend_not_chat_shareable", false], '
    '"origin+member_root myapp-agent-1": ["backend_not_chat_shareable", false], '
    '"origin+member_root slack:C1:1700000000.1": ["backend_not_chat_shareable", '
    'false], "origin+member_root wf:run-1:1": ["backend_not_chat_shareable", false], '
    '"registry": ["mcp_registry_governed", false], "sharing_disabled": '
    '["sharing_disabled", false]}}'
)

_BASE = dict(
    session_key="dashboard:chat-1-1790000000",
    memory_mode="persistent",
    sharing_enabled=True,
    backend="kiro",
    member_context=False,
    remote_workspace=False,
    kas_engine_ready=True,
    member_shares_root=False,
    harness_enabled=True,
)
_ROWS: dict[str, dict] = {
    "ok": {},
    "sharing_disabled": {"sharing_enabled": False},
    "backend": {"backend": "nope"},
    "harness": {"harness_enabled": False},
    "kas_engine": {"backend": "kas", "kas_engine_ready": False},
    "registry": {"backend": "kas", "_governed": True},
    "env": {"remote_workspace": True},
    "memory": {"memory_mode": "temporary"},
    "member": {"member_context": True},
    "member_root": {"member_context": True, "member_shares_root": True},
}
for _origin in (
    "dashboard:chat-1-1790000000",
    "cron:nightly-digest",
    "slack:C1:1700000000.1",
    "wf:run-1:1",
    "myapp-agent-1",
):
    _ROWS["origin " + _origin] = {"session_key": _origin}
    _ROWS["origin+member_root " + _origin] = {
        "session_key": _origin,
        "member_context": True,
        "member_shares_root": True,
    }


@pytest.fixture(autouse=True)
def _fabric_off(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


@pytest.mark.parametrize("sharing, configured, cap", MAIN["cap"])
def test_the_cap_is_mains(sharing, configured, cap):
    assert crs.chat_runtime_cap(sharing_enabled=sharing, configured=configured) == cap


def test_the_engine_floor_is_mains():
    assert list(crs.KAS_CHAT_SHARING_MIN_ENGINE) == MAIN["min_engine"]
    assert [[v, crs.engine_shares_chats(v)] for v, _ in MAIN["engine"]] == MAIN["engine"]


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_each_refusal_is_mains(row):
    args = dict(_BASE)
    overrides = dict(_ROWS[row])
    governed = overrides.pop("_governed", False)
    args.update(overrides)
    with patch("kiro_crew.kas_registry_loopback.host_is_registry_governed", return_value=governed):
        got = [crs.chat_sharing_ineligible_reason(**args), crs.eligible_for_chat_sharing(**args)]
    assert got == MAIN["reason"][row]


def test_the_key_is_mains():
    kw = dict(
        tool_search=None,
        memory_mode="persistent",
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
        work_dir="/w",
        agent="kirocrew",
        model="m",
        sandbox_mode="auto",
        extra_env={},
        acp_backend="kas",
        reasoning_effort="",
        spec_generation="g",
        launch_agent="",
        sandbox_tier="auto",
        forward_ssh=False,
        account_era="acct",
        tree_root="dashboard:chat-1",
        member_id="",
        memory_store="",
    )
    params = inspect.signature(crs.ChatRuntimeKey.build).parameters
    key = crs.ChatRuntimeKey.build(**{a: v for a, v in kw.items() if a in params})
    assert [f.name for f in dataclasses.fields(key)] == MAIN["key_fields"]
    # Main's ``_freeze_path`` spells the folder through ``Path``, so it keys this
    # platform's separator: main's own answer here, not the Linux spelling it was printed with.
    want = {**MAIN["key"], "work_dir": str(Path(MAIN["key"]["work_dir"]))}
    assert json.loads(json.dumps(dataclasses.asdict(key), default=repr)) == want


# ── The sharing seams, switch off ──
#
# Each case passes on main (MAIN_BASE, ``git archive``) and on this branch with the
# switch off, and goes red when its seam's switch read is forced on.

_SWITCH = "KIROCREW_RUNTIME_FABRIC"
_CHAT = "dashboard:chat-1-1790000000"


def _previews_cfg(previews: dict):
    from types import SimpleNamespace

    agent = SimpleNamespace(chat_runtime_sharing_max_sessions=4)
    return SimpleNamespace(dashboard=SimpleNamespace(feature_previews=previews), agent=agent)


def _placement_class_off(monkeypatch, previews: dict) -> str | None:
    """Which placement class ``resolve_chat_share`` returns off, by its dotted name."""
    import asyncio
    import importlib

    from chat_runtime_sharing_helpers import _PlacementProvider

    import kiro_crew.sandbox as sandbox_mod
    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.config import live
    from kiro_crew.providers import chat_share

    monkeypatch.setenv(_SWITCH, "0")
    monkeypatch.setattr(live, "snapshot", lambda: _previews_cfg(previews))
    monkeypatch.setattr(sandbox_mod, "effective_sandbox_mode", lambda mode: mode)
    monkeypatch.setattr(sandbox_mod, "_forward_ssh_auth_sock", lambda mode, hidden: False)
    readers = {
        "agent_spec_generation": lambda w, a: "gen-1",
        "kas_chat_sharing_ready": lambda pin="": True,
        "agent_spawns_native_subagents": lambda w, a, b="": False,
        "agent_pins_tool_surface": lambda w, a, t, **_kw: False,
    }
    # The fabric's module gets the same readers, so a seam forced on would place.
    for name in ("kiro_crew.providers.chat_share", "kiro_crew.providers.chat_share_fabric"):
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError:  # main has no fabric module
            continue
        for attr, reader in readers.items():
            monkeypatch.setattr(module, attr, reader, raising=False)
    placement = asyncio.run(
        chat_share.resolve_chat_share(
            _PlacementProvider(backend=ACP_BACKEND_KAS),
            work_dir="/w",
            agent="kirocrew",
            sandbox_mode="auto",
            extra_env={},
            mcp_gateway_overlay=None,
            mcp_gateway_socket=None,
            configured_model="",
            launch_agent="",
            remote_workspace=False,
        )
    )
    return None if placement is None else f"{type(placement).__module__}.{type(placement).__name__}"


def test_off_a_stored_preview_places_with_mains_class(monkeypatch):
    got = _placement_class_off(monkeypatch, {"chat_runtime_sharing": True})
    assert got == "kiro_crew.providers.chat_share.ChatSharePlacement"


def test_off_with_no_preview_nothing_is_placed(monkeypatch):
    assert _placement_class_off(monkeypatch, {}) is None


class _SessionUp(Exception):
    """Raised where the start builds its provider: the session is up by then."""


def _start_off(monkeypatch, *, up: bool):
    """A shared start, switch off: up to the provider build, or failing at session/new."""
    import asyncio
    import logging
    from unittest.mock import AsyncMock, MagicMock, patch

    from test_failed_start_keeps_runtime import _kiro_provider, _runtime

    monkeypatch.setenv(_SWITCH, "0")
    provider = _kiro_provider()
    rt = _runtime(AsyncMock())
    if up:
        rt.create_session = AsyncMock(return_value=MagicMock(session_id="sess-up"))
    share = MagicMock(lease="lease-1", joined=True, leases_on_runtime=2)
    share.place = AsyncMock(return_value=rt)
    share.abandon = AsyncMock()
    records: list[str] = []
    handler = logging.Handler()
    handler.emit = lambda record: records.append(record.getMessage())  # type: ignore[method-assign]
    logger = logging.getLogger("kiro_crew.providers.acp")
    logger.addHandler(handler)
    try:
        with (
            patch(
                "kiro_crew.providers.chat_share.resolve_chat_share",
                AsyncMock(return_value=share),
            ),
            patch(
                "kiro_crew.providers.acp.AcpSessionProvider",
                side_effect=_SessionUp,
            ),
        ):
            with pytest.raises(_SessionUp if up else TimeoutError):
                asyncio.run(provider._start_kiro_runtime())
    finally:
        logger.removeHandler(handler)
    return rt, share, [r for r in records if "session setup failed" in r]


def test_off_a_shared_start_that_comes_up_marks_nothing_started(monkeypatch):
    # Forced on, the start asks main's table for ``mark_started``, which it lacks.
    rt, share, _ = _start_off(monkeypatch, up=True)
    share.abandon.assert_awaited_once()
    assert share.abandon.await_args.args == (rt, "sess-up")


def test_off_a_failed_shared_start_abandons_with_mains_two_arguments(monkeypatch):
    rt, share, lines = _start_off(monkeypatch, up=False)
    assert share.abandon.await_args.args == (rt, None)
    assert share.abandon.await_args.kwargs == {}
    assert len(lines) == 1 and lines[0].endswith("; killing the runtime")


def test_off_the_reset_survivor_check_loads_no_spare_count(monkeypatch):
    import sys

    import kiro_crew
    from kiro_crew.session_lifecycle_parts.teardown import _pid_is_still_held
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    monkeypatch.setenv(_SWITCH, "0")
    # Both names of the module: a leftover attribute would answer ``from kiro_crew import``.
    monkeypatch.delattr(kiro_crew, "runtime_spare", raising=False)
    monkeypatch.delitem(sys.modules, "kiro_crew.runtime_spare", raising=False)
    assert _pid_is_still_held(UNALLOCATABLE_PID) is False
    assert "kiro_crew.runtime_spare" not in sys.modules


def test_off_a_reset_of_the_last_holder_leaves_mains_table_open_to_joins(monkeypatch):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock, patch

    import kiro_crew.runtime_ownership as ro
    from kiro_crew.config import KiroCrewConfig
    from kiro_crew.session import SessionManager
    from kiro_crew.testing.ids import UNALLOCATABLE_PID

    monkeypatch.setenv(_SWITCH, "0")
    closed: list[int] = []
    monkeypatch.setattr(ro.RUNTIME_OWNERSHIP, "close_to_joins", closed.append)
    runtime = MagicMock(pid=UNALLOCATABLE_PID + 7100, acp_backend="kas")
    runtime.is_alive = lambda: True

    provider = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.has_active_turn = lambda: False
    provider.session_activity_at = None
    provider._shared_runtime = True
    provider._client = MagicMock(_pid=runtime.pid, _child_pids={}, _start_time=None)
    provider.lease = None

    async def shutdown(*_a, **_k) -> None:
        if provider.lease is not None:
            await ro.RUNTIME_OWNERSHIP.release(provider.lease)
            provider.lease = None

    provider.shutdown.side_effect = shutdown

    async def scenario() -> None:
        cfg = KiroCrewConfig()
        cfg.session.timeout_secs = 2
        mgr = SessionManager(cfg, provider_factory=lambda session_key=None, **_k: provider)
        await mgr.get_or_create(_CHAT)
        mgr.release(_CHAT)

        async def spawn():
            return runtime

        provider.lease = (await ro.RUNTIME_OWNERSHIP.acquire("k", _CHAT, spawn, cap=16)).lease
        with (
            patch("kiro_crew.platform_compat.pid_exists", return_value=False),
            patch("kiro_crew.platform_compat.kill_process_tree_async", AsyncMock()),
            patch("kiro_crew.platform_compat.kill_pid_async", AsyncMock()),
            patch("kiro_crew.acp.client._get_child_pids", return_value=[]),
            patch("kiro_crew.acp.client._kill_escaped_children", MagicMock()),
        ):
            assert await mgr.reset(_CHAT) is True

    ro._reset_for_tests()
    try:
        asyncio.run(scenario())
    finally:
        ro._reset_for_tests()
    assert closed == []


def test_off_a_stored_sharing_preview_keeps_the_engine_subagent_mount_off():
    from kiro_crew.acp.kas_engine_subagents import engine_subagents_on

    def on(previews: dict) -> bool:
        return engine_subagents_on(
            _previews_cfg(previews), "kirocrew", _CHAT, member_dispatch=False, crew_panel=False
        )

    assert on({"kas_subagents": True}) is True
    assert on({"kas_subagents": True, "chat_runtime_sharing": True}) is False

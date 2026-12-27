"""With the Runtime Fabric off, the dashboard's surfaces are main's.

Each test pins main's answer with the fabric off (no ``KIROCREW_RUNTIME_FABRIC`` in the
environment, as every test runs by default) and the candidate's with it on (the
``runtime_fabric_on`` fixture), for: quiet workers, the consolidation lanes, the
``slot_diff.2`` flag, the sliced slot-list pass, the learned-cap line of
``resource_status``, the listen backlog, the tab-index warm, the default executor's
thread gate and the start value on ``/api/status``.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import consolidation_gate
from kiro_crew.dashboard import quiet_workers
from kiro_crew.dashboard import websocket_hub as ws_hub
from kiro_crew.dashboard import ws_slot_diff

_KEY = "dashboard:chat-worker-1"


def _state() -> SimpleNamespace:
    return SimpleNamespace(
        _person_opened_slots=set(),
        _work_bound_slots={_KEY},
        _background_tasks=set(),
        consolidator=SimpleNamespace(worker_check=None, note_person_opened=MagicMock()),
        get_slot=lambda key: SimpleNamespace(key=key, running=False),
    )


# -- quiet workers ---------------------------------------------------------------


def test_off_a_bound_worker_nobody_opened_is_an_ordinary_chat(monkeypatch) -> None:
    """Main summarizes and consolidates every chat: nothing is quiet, nothing is seeded."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    state = _state()
    monkeypatch.setattr(quiet_workers, "has_binding", lambda key: True)

    async def run() -> None:
        assert await quiet_workers.unopened_worker(state, SimpleNamespace(key=_KEY)) is False
        await quiet_workers.startup_seed({"state": state})
        quiet_workers.note_person_opened(state, _KEY)

    asyncio.run(run())
    quiet_workers.note_bound(state, "dashboard:chat-worker-2")
    assert state.consolidator.worker_check is None
    assert state._work_bound_slots == {_KEY}
    assert state._person_opened_slots == set()
    state.consolidator.note_person_opened.assert_not_called()


@pytest.mark.usefixtures("runtime_fabric_on")
def test_on_a_bound_worker_nobody_opened_is_quiet(monkeypatch) -> None:
    state = _state()

    async def run() -> None:
        assert await quiet_workers.unopened_worker(state, SimpleNamespace(key=_KEY)) is True
        monkeypatch.setattr(quiet_workers, "_bound_worker_keys", lambda: set())
        await quiet_workers.startup_seed({"state": state})
        await asyncio.gather(*list(state._background_tasks))

    asyncio.run(run())
    assert state.consolidator._fabric_worker_check is quiet_workers.has_binding


# -- consolidation lanes ---------------------------------------------------------


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_consolidation_gate_has_main_s_one_lane_off(monkeypatch, fabric) -> None:
    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(consolidation_gate, "_GATE", None)

    async def run() -> tuple[int, list[str]]:
        gate = consolidation_gate.consolidation_pass_gate()
        async with consolidation_gate.consolidation_lane() as first:
            async with consolidation_gate.consolidation_lane() as second:
                return gate._value, [first, second]

    width, keys = asyncio.run(run())
    if fabric:
        assert width == consolidation_gate.CONSOLIDATION_LANES
        assert keys == ["_consolidate", "_consolidate-2"]
    else:
        # Main: Semaphore(1), every turn on CONSOLIDATE_KEY.
        assert width == 1
        assert keys == ["_consolidate", "_consolidate"]


# -- slot list frames ------------------------------------------------------------


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_a_slot_diff_2_tab_is_served_slot_diff_1_off(monkeypatch, fabric) -> None:
    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    ws: dict = {}
    declared = {ws_hub.SLOT_DIFF_CAPABILITY, ws_hub.SLOT_DIFF_ADDS_CAPABILITY}
    ws_slot_diff.set_flags(ws, True, declared)
    assert ws[ws_hub.SLOT_DIFF_WS_FLAG] is True
    # Off the socket carries only main's flag.
    assert (ws_hub.SLOT_DIFF_ADDS_WS_FLAG in ws) is fabric
    assert ws.get(ws_hub.SLOT_DIFF_ADDS_WS_FLAG, False) is fabric


def test_off_a_long_last_pass_still_broadcasts_inline(monkeypatch) -> None:
    """Main has no sliced pass: every push builds and sends the list in one step."""
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    import sys

    from kiro_crew.dashboard.state_parts import slots_push

    monkeypatch.delitem(sys.modules, "kiro_crew.fabric_slots_push", raising=False)
    loop = asyncio.new_event_loop()
    try:
        fake = SimpleNamespace(
            _serving_loop=loop,
            _running_loop=lambda: loop,
            _slots_last_pass_secs=60.0,
            _slots={f"s{i}": object() for i in range(500)},
            _slots_pass_task=None,
            _slots_push_suspend=False,
            _slots_broadcast_lock=None,
            _do_slots_broadcast=MagicMock(),
        )
        slots_push._trailing_slots_flush(fake)
    finally:
        loop.close()
    fake._do_slots_broadcast.assert_called_once_with()
    assert fake._slots_pass_task is None
    assert "kiro_crew.fabric_slots_push" not in sys.modules


def test_off_a_leading_edge_push_after_a_long_pass_broadcasts_inline(monkeypatch) -> None:
    """The first push after an idle window sends the list in one step, as on main."""
    import sys
    import threading

    from kiro_crew.dashboard.state_parts import slots_push
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    monkeypatch.delitem(sys.modules, "kiro_crew.fabric_slots_push", raising=False)
    loop = asyncio.new_event_loop()
    try:
        fake = SimpleNamespace(
            _complete_slot_list_rebuild_if_ready=lambda: None,
            _slots_broadcast_lock=threading.Lock(),
            _slots_push_suspend=False,
            _slots_push_all_owed=False,
            _slots_push_legacy_owed=False,
            serving_loop=loop,
            _serving_loop=loop,
            _running_loop=lambda: loop,
            _slots_broadcast_interval=0.2,
            _slots_broadcast_last=float("-inf"),
            _slots_broadcast_timer=None,
            _slots_last_pass_secs=60.0,
            _slots={f"s{i}": object() for i in range(500)},
            _slots_pass_task=None,
            _do_slots_broadcast=MagicMock(),
        )
        slots_push.push_slots_update(fake)
    finally:
        loop.close()
    fake._do_slots_broadcast.assert_called_once_with()
    assert fake._slots_broadcast_timer is None
    assert fake._slots_pass_task is None
    assert "kiro_crew.fabric_slots_push" not in sys.modules


# -- resource_status -------------------------------------------------------------


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_adaptive_block_carries_no_learned_cap_off(monkeypatch, fabric) -> None:
    from kiro_crew import resource_status
    from kiro_crew.adaptive import controller

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(controller, "current_state", lambda: {"mode": "adaptive"})
    state = resource_status.adaptive_state()
    assert state is not None
    assert ("learned_throttle_cap" in state) is fabric
    lines = resource_status.adaptive_summary_lines(state)
    assert any("Learned throttle cap" in line for line in lines) is fabric


# -- start-up extras -------------------------------------------------------------


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_listen_backlog_is_aiohttp_s_default_off(monkeypatch, fabric) -> None:
    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew.dashboard.listen_backlog import dashboard_listen_backlog

    assert dashboard_listen_backlog() == (2048 if fabric else 128)


def test_off_the_post_bind_tab_index_warm_starts_nothing(monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    from kiro_crew import history_projection_reads_fabric
    from kiro_crew.dashboard.server_runtime.maintenance import _kick_tab_index_warm

    warm = MagicMock()
    monkeypatch.setattr(history_projection_reads_fabric, "warm_tab_id_index", warm)
    log = SimpleNamespace(_read_projection=object())
    state = SimpleNamespace(conversation_log=log, _background_tasks=set())

    async def run() -> None:
        _kick_tab_index_warm(state)
        await asyncio.gather(*list(state._background_tasks))

    asyncio.run(run())
    assert state._background_tasks == set()
    warm.assert_not_called()


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_default_executor_has_no_thread_gate_off(monkeypatch, fabric) -> None:
    from kiro_crew import cpu_lane, executors

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")

    async def run() -> object:
        executors.configure_default_executor()
        pool = asyncio.get_running_loop()._default_executor  # type: ignore[attr-defined]
        gate = getattr(pool, "_gate", "missing")
        pool.shutdown(wait=False)
        return gate

    gate = asyncio.run(run())
    # MAIN_BASE value: getattr(default executor, "_gate", "missing") == "missing"
    assert gate == (cpu_lane.THREAD_GATE if fabric else "missing")


# -- the embed pools and their admission -----------------------------------------


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_embed_pools_and_admission_are_main_s_eight_off(monkeypatch, fabric) -> None:
    from kiro_crew import executors

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(executors, "_embed_pool", None)
    monkeypatch.setattr(executors, "_recall_pool", None)
    # The width the module read from a 32-CPU host, on any host: on a host of 16 CPUs
    # or fewer the fabric's width is also 8, and the off pin would bite on nothing.
    monkeypatch.setattr(executors, "_FABRIC_EMBED_WORKERS", 16)

    async def run() -> int:
        return executors._memory_admission(asyncio.get_running_loop())._value

    width = asyncio.run(run())
    embed, recall = executors.embed_executor(), executors.recall_executor()
    try:
        pools = (embed._max_workers, recall._max_workers)
    finally:
        embed.shutdown(wait=False)
        recall.shutdown(wait=False)
    if fabric:
        from kiro_crew.executors_fabric import EMBED_ADMISSION_WIDTH

        assert width == EMBED_ADMISSION_WIDTH
        assert pools == (16, 16)
    else:
        # Main: _MAX_EMBED_WORKERS = 8 for both pools and both admissions.
        assert width == 8
        assert pools == (8, 8)


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_admission_deadline_raises_at_the_first_timeout_off(monkeypatch, fabric) -> None:
    """Main: ``wait_for(sem.acquire(), timeout)`` raises when the window ends, even if
    some slot was released and taken by another waiter meanwhile."""
    from kiro_crew import executors

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    windows: list[int] = []
    real_wait = asyncio.wait

    async def run() -> None:
        sem = executors._memory_admission(asyncio.get_running_loop())
        while sem._value:
            await sem.acquire()

        async def window_ends(fs, timeout=None):  # each window: a release, then no slot
            windows.append(len(windows))
            if len(windows) == 1:
                sem.releases += 1
            return set(), set(fs)

        monkeypatch.setattr(asyncio, "wait", window_ends)
        try:
            with pytest.raises(executors.EmbedAdmissionTimeout):
                # asyncio.wait is replaced above, so no clock runs.
                # Off, main's wait_for ends at 0.05 s; on, asyncio.wait is faked.
                deadline = 30.0 if fabric else 0.05
                await executors.acquire_embed_admission(timeout=deadline)  # flake-ok: wait faked
        finally:
            monkeypatch.setattr(asyncio, "wait", real_wait)

    asyncio.run(run())
    # MAIN_BASE value: main's wait_for calls asyncio.wait 0 times
    assert len(windows) == (2 if fabric else 0)


# -- the listen backlog at each bind site ------------------------------------------


class _Site:
    """An aiohttp site double that records its keyword arguments and never binds."""

    seen: list[dict] = []

    def __init__(self, runner, target, **kwargs) -> None:  # noqa: ARG002
        _Site.seen.append(kwargs)

    async def start(self) -> None:
        raise RuntimeError("a test site does not start")


def _backlog_kwargs(fabric: bool) -> dict:
    """Main passed no ``backlog``: aiohttp's own 128 applies."""
    return {"backlog": 2048} if fabric else {}


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_reservation_listens_with_main_s_128_off(monkeypatch, fabric) -> None:
    # The facade binds the owner's names (``agent_ipc`` among them) when it loads.
    from kiro_crew.dashboard import server  # noqa: F401
    from kiro_crew.dashboard.server_runtime import listener

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    listens: list[int] = []

    class _Sock:
        def __init__(self, *_args) -> None:
            pass

        def setsockopt(self, *_args) -> None:
            pass

        def bind(self, _address) -> None:
            pass

        def listen(self, backlog: int) -> None:
            listens.append(backlog)

        def close(self) -> None:
            pass

    monkeypatch.setattr(listener.socket, "socket", _Sock)
    listener._bind_once("127.0.0.1", 0)
    assert listens == [2048 if fabric else 128]


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
@pytest.mark.parametrize("site", ["secondary", "unix", "agent"])
def test_each_site_is_built_as_main_built_it_off(monkeypatch, tmp_path, fabric, site) -> None:
    from aiohttp import web

    from kiro_crew.dashboard import agent_ipc
    from kiro_crew.dashboard import server as listener  # the owner's functions run here

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(_Site, "seen", [])
    monkeypatch.setattr(web, "SockSite", _Site)
    monkeypatch.setattr(web, "UnixSite", _Site)
    if site == "secondary":
        monkeypatch.setattr(listener, "_bind_once", lambda host, port: MagicMock())
        call = listener._start_secondary_loopback_site(MagicMock(), 1, "127.0.0.1")
    elif site == "unix":
        if listener.platform_compat.IS_WINDOWS:
            pytest.skip("POSIX-only site")
        monkeypatch.setattr(listener, "dashboard_socket_path", lambda port: tmp_path / "d.sock")
        call = listener._start_dashboard_unix_site(MagicMock(), 1)
    else:
        if agent_ipc.platform_compat.IS_WINDOWS:
            pytest.skip("POSIX-only site")
        monkeypatch.setattr(agent_ipc, "agent_socket_path", lambda port: tmp_path / "a.sock")
        monkeypatch.setattr(agent_ipc, "_prepare_socket_path", lambda path: None)
        call = agent_ipc.start_agent_site(MagicMock(), 1)
    assert asyncio.run(call) is None  # the double refuses to start: each site degrades
    assert _Site.seen == [_backlog_kwargs(fabric)]


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_dashboard_s_own_site_is_built_as_main_built_it_off(
    monkeypatch, tmp_path, fabric
) -> None:
    import test_dashboard_server_startup_coverage as harness

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    seen: list[dict] = []

    class _Started(harness._FakeSockSite):
        def __init__(self, runner, sock, **kwargs) -> None:
            seen.append(kwargs)
            super().__init__(runner, sock)

    monkeypatch.setattr(harness, "_FakeSockSite", _Started)
    # The harness's fake primary socket reports a fixed port, and the second loopback
    # family would bind it for real: an inert socket instead, so the boot binds nothing
    # and the second site is still built through the double above.
    from kiro_crew.dashboard import server as srv

    monkeypatch.setattr(srv, "_bind_once", lambda host, port: MagicMock())

    async def boot() -> None:
        async with harness._dashboard(tmp_path, monkeypatch):
            pass

    asyncio.run(boot())
    # The dashboard's site, then the second loopback family's (its bind is the double).
    assert seen == [_backlog_kwargs(fabric)] * 2


# -- the slot-list delta main computes -------------------------------------------


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_a_list_after_a_duplicate_keyed_base_is_main_s_delta_off(monkeypatch, fabric) -> None:
    """A base sent with a key twice, then the list without the second copy: main's
    ``_delta`` reads one row removed and sends a delta; the fabric's reads the second
    row as moved to the end, which a ``slot_diff.1`` tab can only get in full."""
    import json

    from kiro_crew.dashboard.state_parts import slots_diff

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    sent: list[str] = []
    state = SimpleNamespace(
        _slot_diff_bases=None,
        _slot_diff_seq=0,
        _owner_ws_clients=set(),
        _spawn_ws_send=lambda ws, msg: sent.append(msg),
        _remove_ws=lambda ws: None,
    )
    ws = {ws_hub.SLOT_DIFF_WS_FLAG: True}

    def send(keys: list[str]) -> str:
        texts = [json.dumps({"key": key, "pad": "x" * 400}) for key in keys]
        rows = [{"key": key} for key in keys]
        slots_diff.send_slot_diffs(state, "owner", [ws], rows, {"yolo": "false"}, texts)
        return json.loads(sent[-1])["type"]

    assert send(["a", "b", "a"]) == "slots"
    assert send(["a", "b"]) == ("slots" if fabric else "slots_diff")


# -- the liveness and peer-check pools -------------------------------------------


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_consults_run_on_the_subprocess_pool_off(monkeypatch, fabric) -> None:
    from kiro_crew import executors
    from kiro_crew.acp import liveness

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(executors, "_liveness_pool", None)

    async def ran_on() -> str:
        verdict, _reason = await liveness.consult_offloaded(
            SimpleNamespace(_consult_future=None),
            lambda: (threading.current_thread().name, ""),
            (),
            executor_factory=executors.subprocess_executor,
        )
        return verdict

    name = asyncio.run(ran_on())
    pool = executors._liveness_pool
    if fabric:
        from kiro_crew.executors_fabric import LIVENESS_THREAD_PREFIX

        assert name.startswith(LIVENESS_THREAD_PREFIX)
        pool.shutdown(wait=False)
    else:
        # Main runs them on subprocess_executor(): no pool of their own, no threads.
        assert name.startswith(executors.subprocess_executor()._thread_name_prefix)
        assert pool is None


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_peer_check_runs_on_mains_own_pool_either_way(monkeypatch, fabric) -> None:
    """Main runs the internal-request peer check on its own pool; so does the fabric."""
    from kiro_crew import executors, internal_caller_pool

    if fabric:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    monkeypatch.setattr(internal_caller_pool, "_peer_pool", None)
    got = internal_caller_pool.peer_identity_executor()
    try:
        assert got is not executors.subprocess_executor()
        assert got._thread_name_prefix == "mc-peerid"
        assert got._max_workers == internal_caller_pool.MAX_PEER_IDENTITY_WORKERS
    finally:
        got.shutdown(wait=False)


@pytest.mark.parametrize("fabric", [False, True], ids=["off", "on"])
def test_the_status_names_the_frozen_switch_only_while_it_is_on(
    monkeypatch, tmp_path, fabric
) -> None:
    """The Feature previews page shows chat sharing by this value, not by the saved
    switch, which here says the opposite. Off, the payload has no key main's lacks."""
    from test_handlers_system_meminfo_unavailable import _status_body

    from kiro_crew import edition_locks

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1" if fabric else "0")
    monkeypatch.setattr(edition_locks, "preview_on", lambda *_: not fabric)
    body = asyncio.run(_status_body(monkeypatch, tmp_path, {}))
    assert body.get("runtime_fabric_at_start", "absent") == (True if fabric else "absent")

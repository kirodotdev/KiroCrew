"""Main's own tests for ``test_chat_runtime_share.py``, kept as main has them, run with the runtime fabric off.

The branch rewrote or replaced these in that file for the fabric. Each still holds
with the switch off. The module scaffolding is main's, trimmed to what they use.
"""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

import kiro_crew.runtime_ownership as ro
from kiro_crew.metrics import chat_runtime_share as crs
from kiro_crew.testing.ids import UNALLOCATABLE_PID


@pytest.fixture(autouse=True)
def _switch_off(_floor_monkeypatch):
    """Main's tests: the runtime fabric stays off here, even in a run that turns it on."""
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


class _Rec:
    enabled = True

    def __init__(self) -> None:
        self.counters: list[dict] = []

    def counter(self, name, value=1, *, attrs=None, **kwargs) -> None:
        self.counters.append({"name": name, "attrs": dict(attrs or {})})

    def histogram(self, *a, **k) -> None:
        pass


@pytest.fixture
def rec():
    r = _Rec()
    with patch("kiro_crew.metrics.provider.get_recorder", return_value=r):
        yield r


@pytest.fixture(autouse=True)
def _fresh_tables():
    ro._reset_for_tests()
    crs._in_use = False
    yield
    ro._reset_for_tests()
    crs._in_use = False


def _named(rec: _Rec, name: str) -> list[dict]:
    return [c["attrs"] for c in rec.counters if c["name"] == name]


class _Runtime:
    """What the ownership table probes: ``pid`` and ``is_alive``."""

    def __init__(self, offset: int = 0) -> None:
        self.pid = UNALLOCATABLE_PID + offset

    def is_alive(self) -> bool:
        return True


def _leases(runtime: Any, n: int, *, key: Any = "share-key") -> None:
    """Put *n* chat leases on *runtime* under *key*, as placement does."""

    async def spawn():
        return runtime

    async def take():
        for i in range(n):
            await ro.RUNTIME_OWNERSHIP.acquire(key, f"dashboard:chat-{i}-1", spawn, cap=10)

    asyncio.run(take())


# -- closed value lists ---------------------------------------------------------


def test_bucket_edges_are_inclusive():
    assert crs.delay_bucket(1.0) == "le_1s"
    assert crs.delay_bucket(1.01) == "le_2s"
    assert crs.delay_bucket(60.0) == "le_60s"
    assert crs.delay_bucket(60.01) == "gt_60s"
    assert crs.delay_bucket(-3) == "le_1s"
    assert crs.rss_bucket(512) == "le_512m"
    assert crs.rss_bucket(8193) == "gt_8g"
    assert crs.tenants_bucket(1) == "1"
    assert crs.tenants_bucket(3) == "3"
    assert crs.tenants_bucket(4) == "4-7"
    assert crs.tenants_bucket(7) == "4-7"
    # The default per-process cap is 10: a full process reads apart from a half-full one.
    assert crs.tenants_bucket(8) == "8-10"
    assert crs.tenants_bucket(10) == "8-10"
    assert crs.tenants_bucket(11) == "11+"
    assert crs.tenants_bucket(64) == "11+"
    assert crs.tenants_bucket(True) == crs.OTHER


# -- adoption -------------------------------------------------------------------


def _cfg(on: bool):
    from kiro_crew.acp.chat_runtime_sharing import CHAT_RUNTIME_SHARING_PREVIEW
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {CHAT_RUNTIME_SHARING_PREVIEW: True} if on else {}
    return cfg


def _toggle_applier():
    from aiohttp import web

    from kiro_crew.dashboard.server import _register_config_watch

    app = web.Application()
    state = SimpleNamespace(workflow_service=None, channel_manager=None)
    state.set_dynamic_cards_enabled = MagicMock()
    _register_config_watch(app, state, None)
    subs = {s.name: s for s in app["config_watch_subscriptions"]}
    return subs["dashboard.chat_runtime_sharing_toggle"].callback()


def test_the_dashboard_counts_each_flip_from_any_writer_and_no_held_value(rec):
    from kiro_crew.config.live import ConfigChange

    apply = _toggle_applier()
    changed = frozenset({"dashboard.feature_previews.chat_runtime_sharing"})
    for old, new in ((False, True), (True, True), (True, False)):
        apply(ConfigChange(old=_cfg(old), new=_cfg(new), changed=changed))
    assert _named(rec, crs.TOGGLED) == [{"state": "on"}, {"state": "off"}]


# -- placement --------------------------------------------------------------------


def test_a_founding_and_a_joining_placement_are_counted_with_their_tenants(rec):
    from chat_runtime_sharing_helpers import confirming, make_placement

    rt = _Runtime(1)

    async def spawn():
        return rt

    async def scenario():
        for n in (1, 2):
            p = make_placement(
                session_key=f"dashboard:chat-{n}-1790000000",
                tree_root="dashboard:chat-1-1790000000",
            )
            p._read_confirmation = confirming(("gen-1", "acct-A", "auto", False, True))
            await p.place(spawn)

    asyncio.run(scenario())
    assert _named(rec, crs.PLACED) == [
        {"outcome": "spawned", "reason": "none", "tenants": "1", "tree": "chat", "harness": "kiro"},
        {"outcome": "joined", "reason": "none", "tenants": "2", "tree": "chat", "harness": "kiro"},
    ]


def test_a_refused_start_is_counted_with_its_reason(rec):
    from chat_runtime_sharing_helpers import _PlacementProvider

    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.providers import chat_share
    from kiro_crew.providers.chat_share import resolve_chat_share

    async def scenario():
        with (
            patch("kiro_crew.config.live.snapshot", return_value=_cfg(True)),
            patch.object(chat_share, "kas_chat_sharing_ready", return_value=True),
        ):
            return await resolve_chat_share(
                _PlacementProvider(backend=ACP_BACKEND_KAS),
                work_dir="/home/u/.kirocrew/workspace",
                agent="kirocrew",
                sandbox_mode="auto",
                extra_env={},
                mcp_gateway_overlay=None,
                mcp_gateway_socket=None,
                configured_model="",
                launch_agent="",
                remote_workspace=True,
            )

    assert asyncio.run(scenario()) is None
    assert _named(rec, crs.PLACED) == [
        {
            "outcome": "refused",
            "reason": "session_environment",
            "tenants": "none",
            "tree": "none",
            "harness": "kas",
        }
    ]


def test_a_harness_switched_off_is_counted_under_that_harness(rec):
    from chat_runtime_sharing_helpers import _PlacementProvider

    from kiro_crew.acp_backends import ACP_BACKEND_KAS
    from kiro_crew.providers import chat_share
    from kiro_crew.providers.chat_share import resolve_chat_share

    cfg = _cfg(True)
    cfg.agent.chat_runtime_sharing_harnesses = {ACP_BACKEND_KAS: False}

    async def scenario():
        with (
            patch("kiro_crew.config.live.snapshot", return_value=cfg),
            patch.object(chat_share, "kas_chat_sharing_ready", return_value=True),
        ):
            return await resolve_chat_share(
                _PlacementProvider(backend=ACP_BACKEND_KAS),
                work_dir="/home/u/.kirocrew/workspace",
                agent="kirocrew",
                sandbox_mode="auto",
                extra_env={},
                mcp_gateway_overlay=None,
                mcp_gateway_socket=None,
                configured_model="",
                launch_agent="",
                remote_workspace=False,
            )

    assert asyncio.run(scenario()) is None
    assert _named(rec, crs.PLACED) == [
        {
            "outcome": "refused",
            "reason": "harness_switched_off",
            "tenants": "none",
            "tree": "none",
            "harness": "kas",
        }
    ]


# -- effect: the census gauges -----------------------------------------------------


def _collect() -> dict[str, list]:
    reader = InMemoryMetricReader()
    provider = MeterProvider(metric_readers=[reader])
    crs.register_chat_runtime_share_gauges(provider.get_meter("test"))
    data = reader.get_metrics_data()
    provider.shutdown()
    out: dict[str, list] = {}
    if data is None:
        return out
    for rm in data.resource_metrics:
        for sm in rm.scope_metrics:
            for metric in sm.metrics:
                out[metric.name] = [dp.value for dp in metric.data.data_points]
    return out


# -- effect: memory, reclaim, crashes ----------------------------------------------


class _DeadRuntime(_Runtime):
    def is_alive(self) -> bool:
        return False


# -- lag and stalls: one real turn through the session handle -------------------


class _Clock:
    """The turn module's monotonic clock, moved by the backend instead of by sleeping."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


class _Backend:
    """Answers one prompt with a chunk and *stop*, *delay* clock-seconds after it was sent."""

    def __init__(
        self, queue: asyncio.Queue, clock: _Clock, *, delay: float, stop: str, backend: str
    ) -> None:
        self.pid = UNALLOCATABLE_PID + 4343
        self.is_alive = MagicMock(return_value=True)
        self.supports_image_prompt = False
        self.acp_backend = backend
        self._last_activity = time.monotonic()
        self._queue = queue
        self._clock = clock
        self._delay = delay
        self._stop = stop

    def session_activity_at(self, session_id: str):
        return None

    def mark_turn_active(self, session_id: str, active: bool) -> None:
        pass

    async def send_request(self, method: str, params: dict) -> int:
        from kiro_crew.acp.types import METHOD_SESSION_UPDATE, JsonRpcMessage

        async def answer():
            # Runs once the turn waits on its queue, after it stamped the send.
            self._clock.now += self._delay
            self._queue.put_nowait(
                JsonRpcMessage(
                    method=METHOD_SESSION_UPDATE,
                    params={
                        "sessionId": "sA",
                        "update": {"sessionUpdate": "agent_message_chunk", "text": "pong"},
                    },
                )
            )
            self._queue.put_nowait(JsonRpcMessage(id=1, result={"stopReason": self._stop}))

        asyncio.ensure_future(answer())
        return 1

    async def send_notification(self, method: str, params: dict) -> None:
        pass


class _UnsharedClient:
    """What ``AcpClient.stream_events`` reads, for a turn on a process of its own."""

    def __init__(self, clock: _Clock, *, delay: float, backend: str) -> None:
        self._acp_backend = backend
        self._registered_session = False
        # The injected turn clock, moved by this double's backend instead of by waiting.
        self._turn_clock = clock.monotonic
        self._turn_done = asyncio.Event()
        self._clock = clock
        self._delay = delay

    @property
    def backend(self) -> str:
        return self._acp_backend

    async def ensure_ready(self) -> None:
        pass

    async def _send_prompt(self, message, *, allow_image=True, prompt_gate=None) -> int:
        return 7

    async def _dispatch_prompt_events(self, req_id: int, timeout: float):
        from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent

        self._clock.now += self._delay
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="pong")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


# -- fallbacks: the engine download --------------------------------------------------


# -- registration ---------------------------------------------------------------------

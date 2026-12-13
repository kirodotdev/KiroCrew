"""``GET /api/telemetry/startup`` answers a Shared Crew teammate, so it shows no held name.

The handler runs no owner check of its own (``routes/system.py`` registers it
bare), and a teammate passes the owner gate anyway
(``shared_crew.teammate_access``). So the route's shard reader drops every name in
``product_metrics.HELD_FROM_EXPORT``, for the owner as for anyone else.

Nothing is held today: ``kirocrew.feature.used`` is exported, and the route lists
it to both, as it lists every other counter. The hold is checked with a test-only
name (``_HELD``).
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from shared_crew_host_isolation import host_isolation  # noqa: F401
from teammate_caller import enable_teammates, publish_teammate

from kiro_crew.dashboard.handlers import telemetry as h
from kiro_crew.dashboard.handlers import usage as usage_mod
from kiro_crew.dashboard.handlers.source_providers import (
    is_host_owner_dashboard_request,
    is_owner_dashboard_request,
)
from kiro_crew.feature_days import FEATURE_USED
from kiro_crew.shared_crew import owner, people

pytestmark = pytest.mark.usefixtures("host_isolation")

OWNER = "U0OWNER"
_SHOWN = "kirocrew.zz.shown_probe"
_HELD = "kirocrew.zz.held_probe"
_AT = 1_780_000_000
_DAY = 86400


class _FrozenDateTime(datetime):
    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        return datetime.fromtimestamp(_AT, tz)


class _FrozenTime:
    """The ``time`` module with ``time()`` and ``time_ns()`` pinned to ``_AT``."""

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)

    @staticmethod
    def time() -> float:
        return float(_AT)

    @staticmethod
    def time_ns() -> int:
        return _AT * 10**9


@pytest.fixture(autouse=True)
def _fresh(tmp_path: Path, _floor_monkeypatch: pytest.MonkeyPatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    people.reset_for_tests()
    owner.set_owner_subject(OWNER)
    for mod in (h, usage_mod):
        _floor_monkeypatch.setattr(mod, "time", _FrozenTime())
        _floor_monkeypatch.setattr(mod, "datetime", _FrozenDateTime)
    # The route reads the set it imported: the real one, plus a test-only name.
    _floor_monkeypatch.setattr(h, "HELD_FROM_EXPORT", h.HELD_FROM_EXPORT | {_HELD})
    yield
    people.reset_for_tests()


def _shard(directory: Path, names: "tuple[str, ...]") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    point = {"value": 1.0, "time_unix_nano": _AT * 10**9, "attributes": {"feature": "chat"}}
    metrics = [
        {"name": name, "data": {"aggregation_temporality": 1, "data_points": [point]}}
        for name in names
    ]
    line = {"resource_metrics": [{"scope_metrics": [{"metrics": metrics}]}]}
    day = datetime.fromtimestamp(_AT, timezone.utc).strftime("%Y-%m-%d")
    path = directory / f"metrics-{day}-77.jsonl"
    path.write_text(json.dumps(line) + "\n", encoding="utf-8")
    return path


def _request(who: str) -> Any:
    app = web.Application()
    app["state"] = SimpleNamespace(owner_id=OWNER)
    request = make_mocked_request(
        "GET", f"/api/telemetry/startup?since={_AT - _DAY}&until={_AT + _DAY}", app=app
    )
    if who == "teammate":
        publish_teammate(request)
    else:
        request["app"] = ""
        request["is_dashboard_user"] = True
        request["user"] = OWNER
    return request


@pytest.mark.parametrize("who", ["teammate", "owner"])
@pytest.mark.asyncio
async def test_the_startup_route_lists_the_feature_day_counter_and_no_held_name(
    who: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    metrics_dir = tmp_path / "metrics"
    _shard(metrics_dir, (_SHOWN, FEATURE_USED, _HELD))
    state = h._TelemetryState(
        enabled=True,
        directory=metrics_dir,
        env_pinned=False,
        env_var=h.TELEMETRY_ENV_VAR,
        otlp_configured=False,
        retention_days=0,
    )
    monkeypatch.setattr(h, "_telemetry_cfg", lambda: state)
    monkeypatch.setattr(h, "_CACHE", None)
    monkeypatch.setattr(h, "_CACHE_KEY", None)
    monkeypatch.setattr(h, "_context_block", lambda _w: None)
    monkeypatch.setattr(h, "_cost_block", lambda _w: None)

    request = _request(who)
    # Who is asking: a teammate is not the machine owner, and passes its gate anyway.
    assert is_host_owner_dashboard_request(request) is (who == "owner")
    assert is_owner_dashboard_request(request)

    response = await h.api_telemetry_startup(request)
    assert isinstance(response, web.Response) and response.status == 200
    assert isinstance(response.body, bytes)
    names = {row["name"] for row in json.loads(response.body.decode("utf-8"))["other"]}
    assert _SHOWN in names
    assert FEATURE_USED in names
    assert _HELD not in names


def test_the_shard_reader_drops_every_held_name(tmp_path: Path) -> None:
    shard = _shard(tmp_path, (_SHOWN, FEATURE_USED, *sorted(h.HELD_FROM_EXPORT)))
    names = {row["name"] for row in h._aggregate([shard])["other"]}
    assert names == {_SHOWN, FEATURE_USED}

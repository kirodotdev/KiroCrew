"""The level-26 context reads: the sealed enable, the data home and the dashboard's lists.

What is pinned: ``ctx.lifecycle.host_exec_granted`` is the sandbox-sealed owner-enable
marker for the context's own name only, and fails closed; ``ctx.data_home`` is the
gateway's own ``config_dir()`` at each access; ``ctx.model_list`` and
``ctx.agent_roster`` are the dashboard's own handlers given the app's request
unchanged, their response handed back as is, and refuse anything but a request before
a handler runs; and the backend SDK's settings reads are the gateway's own readers.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import context as kc_context
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.apps import host_exec_grants
from kiro_crew.apps.backend_sdk import config_view
from kiro_crew.apps.context import AppContext, build_app_context
from kiro_crew.apps.lifecycle_sdk import AppLifecycleSDK
from kiro_crew.config.paths import config_dir
from kiro_crew.dashboard import handlers
from kiro_crew.dashboard.handlers import agent_catalog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "reads-probe"
OTHER = "reads-other"


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, timeout=FALLBACK_TIMEOUT_SECS))


# ── the sealed owner-enable marker ──────────────────────────────────────────


def test_control_the_owners_enable_marker_reads_as_granted() -> None:
    assert host_exec_grants.grant_host_exec(APP)
    assert AppLifecycleSDK(APP).host_exec_granted() is True


def test_no_marker_reads_as_not_granted_whatever_the_install_record_says(monkeypatch) -> None:
    from kiro_crew.apps import manager

    monkeypatch.setattr(manager, "is_app_enabled", lambda name: True)
    lifecycle = AppLifecycleSDK(APP)
    assert lifecycle.is_enabled() is True
    assert lifecycle.host_exec_granted() is False


def test_another_apps_marker_answers_nothing_for_this_app() -> None:
    assert host_exec_grants.grant_host_exec(OTHER)
    assert AppLifecycleSDK(APP).host_exec_granted() is False
    assert AppLifecycleSDK(OTHER).host_exec_granted() is True


def test_a_revoked_marker_reads_as_not_granted() -> None:
    assert host_exec_grants.grant_host_exec(APP)
    assert host_exec_grants.revoke_host_exec(APP)
    assert AppLifecycleSDK(APP).host_exec_granted() is False


def test_a_read_that_raises_fails_closed(monkeypatch) -> None:
    def _broken(name: str) -> bool:
        raise RuntimeError("the grant folder could not be resolved")

    monkeypatch.setattr(host_exec_grants, "host_exec_granted", _broken)
    assert AppLifecycleSDK(APP).host_exec_granted() is False


def test_only_a_plain_true_is_a_grant(monkeypatch) -> None:
    monkeypatch.setattr(host_exec_grants, "host_exec_granted", lambda name: "yes")
    assert AppLifecycleSDK(APP).host_exec_granted() is False


def test_the_marker_is_asked_for_the_contexts_own_name(monkeypatch, tmp_path: Path) -> None:
    asked: list[str] = []
    monkeypatch.setattr(
        host_exec_grants, "host_exec_granted", lambda name: asked.append(name) or True
    )
    ctx = build_app_context(APP, tmp_path)
    assert ctx.lifecycle is not None and ctx.lifecycle.host_exec_granted() is True
    assert asked == [APP]


# ── the data home ───────────────────────────────────────────────────────────


def test_data_home_is_the_gateways_own_data_home(tmp_path: Path) -> None:
    ctx = AppContext(name=APP, data_dir=tmp_path)
    assert ctx.data_home == Path(config_dir())
    assert ctx.data_home.is_absolute()


def test_data_home_is_read_at_each_access(monkeypatch, tmp_path: Path) -> None:
    ctx = AppContext(name=APP, data_dir=tmp_path / "data")
    relocated = tmp_path / "relocated-home"
    monkeypatch.setenv("KIROCREW_HOME", str(relocated))
    assert ctx.data_home == Path(config_dir())
    assert ctx.data_home.name == "relocated-home"


# ── the dashboard's model list and agent roster ─────────────────────────────


def _recording_handler(monkeypatch, module: Any, name: str) -> list[Any]:
    """Replace *module*.*name* with a handler that records its request."""
    seen: list[Any] = []

    async def _handler(request: web.Request) -> web.Response:
        seen.append(request)
        return web.json_response([{"name": "auto"}], status=207)

    monkeypatch.setattr(module, name, _handler)
    return seen


@pytest.mark.parametrize(
    ("method", "module", "name"),
    [
        ("model_list", handlers, "api_models"),
        ("agent_roster", agent_catalog, "api_agent_catalog"),
    ],
)
def test_each_list_is_the_dashboards_handler_given_the_apps_request(
    monkeypatch, tmp_path: Path, method: str, module: Any, name: str
) -> None:
    seen = _recording_handler(monkeypatch, module, name)
    request = make_mocked_request("GET", f"/api/apps/{APP}/models?backend=kiro")
    ctx = AppContext(name=APP, data_dir=tmp_path)

    response = _run(getattr(ctx, method)(request))

    assert seen == [request]
    # Handed back as is: the status a cold or signed-out harness answers stays visible.
    assert isinstance(response, web.Response) and response.status == 207


@pytest.mark.parametrize("method", ["model_list", "agent_roster"])
@pytest.mark.parametrize("not_a_request", [None, {"query": {}}, "GET /api/models"])
def test_a_list_refuses_anything_but_a_request_before_a_handler_runs(
    monkeypatch, tmp_path: Path, method: str, not_a_request: Any
) -> None:
    models = _recording_handler(monkeypatch, handlers, "api_models")
    agents = _recording_handler(monkeypatch, agent_catalog, "api_agent_catalog")
    ctx = AppContext(name=APP, data_dir=tmp_path)
    with pytest.raises(TypeError):
        _run(getattr(ctx, method)(not_a_request))
    assert models == [] and agents == []


def test_the_handler_is_looked_up_when_the_list_is_asked(monkeypatch, tmp_path: Path) -> None:
    ctx = AppContext(name=APP, data_dir=tmp_path)
    request = make_mocked_request("GET", f"/api/apps/{APP}/models")
    first = _recording_handler(monkeypatch, handlers, "api_models")
    _run(ctx.model_list(request))
    second = _recording_handler(monkeypatch, handlers, "api_models")
    _run(ctx.model_list(request))
    assert (first, second) == ([request], [request])


# ── the backend SDK's settings reads ────────────────────────────────────────


def test_the_settings_reads_are_exported_at_seam_level_twenty_six() -> None:
    routed = {name for name, module in sdk._LAZY_EXPORTS.items() if module == "config_view"}
    assert routed == set(config_view.__all__)
    for name in config_view.__all__:
        assert name in sdk.__all__ and name in dir(sdk), name
        assert sdk._EXPORT_LEVELS[name] == 26 <= sdk.SDK_LEVEL, name
        assert getattr(sdk, name) is getattr(config_view, name), name


def test_ui_language_is_the_gateways_resolver_over_the_config(monkeypatch) -> None:
    from kiro_crew.config import loader

    loaded = object()
    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(lambda cls: loaded))
    seen: list[Any] = []
    monkeypatch.setattr(kc_context, "ui_language_tag", lambda cfg: seen.append(cfg) or "de")
    assert sdk.ui_language() == "de"
    assert seen == [loaded]


def test_ui_language_is_unknown_when_the_config_cannot_be_read(monkeypatch) -> None:
    from kiro_crew.config import loader

    def _unreadable(cls: Any) -> Any:
        raise OSError("config.json could not be read")

    monkeypatch.setattr(loader.KiroCrewConfig, "load", classmethod(_unreadable))
    assert sdk.ui_language() == ""


@pytest.mark.parametrize(
    ("value", "tag"),
    [("ja", "ja"), ("zh-CN", "zh-CN"), ("xx", ""), ("en; rm -rf", ""), ("", ""), (None, "")],
)
def test_a_hint_passes_the_same_gate_the_configured_language_does(value: Any, tag: str) -> None:
    assert sdk.normalize_ui_language_tag(value) == tag
    assert sdk.normalize_ui_language_tag(value) == kc_context.normalize_ui_language_tag(value)


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("auto", True),
        ("provider/org/model:tag", True),
        ("model[1m]", True),
        ("", False),
        ("-flag", False),
        ("two words", False),
        ("trailing\n", False),
        (42, False),
        (None, False),
    ],
)
def test_the_picker_id_shape_is_the_dashboards_own_grammar(value: Any, ok: bool) -> None:
    assert sdk.is_model_picker_id(value) is ok


# ── the pin tool ────────────────────────────────────────────────────────────


def _pin_tool(monkeypatch) -> Any:
    """A private copy of ``scripts/adoption_pin.py``; its ``sys.path`` insert stays here."""
    import importlib.util
    import sys

    path = Path(__file__).resolve().parents[1] / "scripts" / "adoption_pin.py"
    spec = importlib.util.spec_from_file_location("adoption_pin_level_26", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setitem(sys.modules, "adoption_pin_level_26", module)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("source", "seam"),
    [
        ("def f(ctx):\n    return ctx.data_home / 'apps'\n", "data_home"),
        ("async def f(ctx, r):\n    return await ctx.model_list(r)\n", "model_list"),
        ("def f(ctx):\n    return getattr(ctx, 'agent_roster', None)\n", "agent_roster"),
        ("def f(ctx, ep):\n    return ctx.entry_point_admission(ep)\n", "entry_point_admission"),
    ],
)
def test_the_pin_tool_counts_each_new_context_read_at_level_twenty_six(
    monkeypatch, tmp_path: Path, source: str, seam: str
) -> None:
    tree = tmp_path / "tree"
    (tree / "backend").mkdir(parents=True)
    (tree / "app.json").write_text('{"name": "reads-probe"}\n', encoding="utf-8")
    (tree / "backend" / "reads.py").write_text(source, encoding="utf-8")
    assert _pin_tool(monkeypatch)._seam_level_uses(tree) == {f"ctx.{seam}": 26}

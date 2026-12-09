"""``ctx.seams``: an app fills a seam core declares from its own context (seam level 66).

The registry is process-global, so every test here works on copies of its tables that
``monkeypatch`` puts back.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import module_loader, seams
from kiro_crew.apps.context import AppContext, build_app_context
from kiro_crew.apps.seams_sdk import REGISTER_OPERATION, SeamsSDK

APP = "probe-app"
OTHER = "other-app"
#: A declared seam no shipped copy fills, so each test starts with it free.
SEAM = seams.SEAM_STOPPED_LOOP_TOMBSTONE


class _Tombstone:
    """A ``StoppedLoopTombstone`` that keeps the stopped loop of its own app's slots."""

    def __init__(self, app_id: str) -> None:
        self.app_id = app_id

    def keeps_stopped_loop(self, slot_key: str, app_id: str) -> bool:
        return app_id == self.app_id


@pytest.fixture()
def registry(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[str, object]]:
    """The real registry after its one-time load, with :data:`SEAM` free."""
    seams.provider(SEAM)  # the one-time load runs before the copies are taken
    providers = {k: v for k, v in seams._providers.items() if k != SEAM}
    kept = {k: v for k, v in seams._builtin_providers.items() if k != SEAM}
    monkeypatch.setattr(seams, "_providers", providers)
    monkeypatch.setattr(seams, "_builtin_providers", kept)
    monkeypatch.setattr(
        module_loader, "_app_load_generation", dict(module_loader._app_load_generation)
    )
    return providers


@pytest.fixture()
def audit_rows(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    recorder = SimpleNamespace(log_api_access=lambda **kw: rows.append(kw))
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: recorder)
    return rows


def _context(tmp_path: Path, name: str = APP) -> AppContext:
    """A context as the gateway's builders make one (``build_app_context``)."""
    return build_app_context(name, tmp_path / name / "data")


def _core_keeps_stopped_loop(app_id: str) -> bool:
    """The core caller's answer for a slot whose persisted provenance is *app_id*."""
    from kiro_crew.dashboard.session_directive_apply_monitor import _keeps_stopped_loop

    return _keeps_stopped_loop(SimpleNamespace(_app=app_id), "slot-key")


def test_every_context_carries_the_seam(tmp_path):
    for ctx in (AppContext(name=APP, data_dir=tmp_path), _context(tmp_path)):
        assert isinstance(ctx.seams, SeamsSDK)
        assert ctx.sdk_level >= 66


class TestOnlyTheOwnId:
    def test_the_provider_is_held_under_the_contexts_own_id(self, registry, tmp_path):
        provider = _Tombstone(APP)
        _context(tmp_path).seams.register(SEAM, provider)
        assert seams.stopped_loop_tombstone() is provider
        assert registry[SEAM] == (APP, provider)
        assert _core_keeps_stopped_loop(APP) is True

    @pytest.mark.parametrize(
        "call",
        [
            pytest.param(lambda s, p: s.register(SEAM, p, OTHER), id="positional"),
            pytest.param(lambda s, p: s.register(SEAM, p, app_id=OTHER), id="keyword"),
        ],
    )
    def test_no_other_id_can_be_named(self, registry, tmp_path, call):
        with pytest.raises(TypeError):
            call(_context(tmp_path).seams, _Tombstone(OTHER))
        assert seams.stopped_loop_tombstone() is None

    def test_another_apps_release_leaves_the_provider(self, registry, tmp_path):
        provider = _Tombstone(APP)
        _context(tmp_path).seams.register(SEAM, provider)
        seams.release_app(OTHER)
        module_loader.unload_app_modules(OTHER)
        assert seams.stopped_loop_tombstone() is provider


class TestOnlyADeclaredSeam:
    def test_a_seam_core_asks_is_declared_and_one_nothing_asks_is_not(self):
        assert seams.SEAM_AWS_ACCOUNT_POLICY in seams.DECLARED_SEAMS
        assert SEAM in seams.DECLARED_SEAMS
        assert seams.SEAM_TRANSFER_STAGING not in seams.DECLARED_SEAMS

    @pytest.mark.parametrize("name", [seams.SEAM_TRANSFER_STAGING, "no_such_seam", "", 7, None])
    def test_an_undeclared_seam_is_refused(self, registry, tmp_path, name):
        before = dict(registry)
        with pytest.raises(ValueError, match="not a seam core declares"):
            _context(tmp_path).seams.register(name, object())
        assert registry == before

    def test_a_none_provider_is_refused(self, registry, tmp_path):
        with pytest.raises(ValueError, match="cannot be None"):
            _context(tmp_path).seams.register(SEAM, None)
        assert SEAM not in registry


class TestOneHolder:
    def test_a_second_apps_context_is_refused(self, registry, tmp_path):
        first = _Tombstone(APP)
        _context(tmp_path).seams.register(SEAM, first)
        with pytest.raises(PermissionError, match=f"already provided by app '{APP}'"):
            _context(tmp_path, OTHER).seams.register(SEAM, _Tombstone(OTHER))
        assert seams.stopped_loop_tombstone() is first

    def test_the_same_apps_loader_run_provider_is_never_replaced(self, registry, tmp_path):
        """A provider the app's adopted tree or wheel copy registered keeps the seam."""
        loaded = _Tombstone(APP)
        # Recorded as the one-time load records what a tree's hook registers.
        registry[SEAM] = seams._builtin_providers[SEAM] = (APP, loaded)
        with pytest.raises(PermissionError, match=f"already provided by app '{APP}'"):
            _context(tmp_path).seams.register(SEAM, _Tombstone(APP))
        assert seams.stopped_loop_tombstone() is loaded
        seams.release_app(APP)
        assert seams.stopped_loop_tombstone() is loaded

    @pytest.mark.parametrize("app_id", [APP, OTHER])
    def test_the_private_registry_cannot_replace_a_context_provider(
        self, registry, tmp_path, app_id
    ):
        held = _Tombstone(APP)
        _context(tmp_path).seams.register(SEAM, held)
        with pytest.raises(ValueError):
            seams.register(SEAM, app_id, _Tombstone(app_id))
        assert seams.stopped_loop_tombstone() is held

    def test_the_same_apps_context_replaces_its_own_provider(self, registry, tmp_path):
        """A retried ``on_startup`` of the same load registers again without failing."""
        _context(tmp_path).seams.register(SEAM, _Tombstone(APP))
        again = _Tombstone(APP)
        _context(tmp_path).seams.register(SEAM, again)
        assert seams.stopped_loop_tombstone() is again


_HOOKS = """
class _Tombstone:
    def keeps_stopped_loop(self, slot_key, app_id):
        return app_id == "probe-app"


async def on_startup(ctx):
    ctx.seams.register("stopped_loop_tombstone", _Tombstone())
"""


class TestReleasedWithTheLoad:
    def test_the_disable_unload_releases_what_on_startup_registered(
        self, registry, monkeypatch, tmp_path
    ):
        monkeypatch.setattr("kiro_crew.apps.execution.third_party_execution_allowed", lambda: True)
        app_dir = tmp_path / APP
        (app_dir / "backend").mkdir(parents=True)
        (app_dir / "backend" / "__init__.py").write_text("", encoding="utf-8")
        (app_dir / "backend" / "hooks.py").write_text(_HOOKS, encoding="utf-8")
        try:
            on_startup = module_loader.load_app_module(APP, app_dir, "backend.hooks:on_startup")
            asyncio.run(on_startup(_context(tmp_path)))
            assert _core_keeps_stopped_loop(APP) is True
        finally:
            module_loader.unload_app_modules(APP)
        assert seams.stopped_loop_tombstone() is None
        assert _core_keeps_stopped_loop(APP) is False
        assert SEAM not in registry

    def test_a_context_of_an_unloaded_load_cannot_register(self, registry, tmp_path):
        stale = _context(tmp_path)
        module_loader.unload_app_modules(APP)
        with pytest.raises(PermissionError, match="unloaded since this context was built"):
            stale.seams.register(SEAM, _Tombstone(APP))
        assert seams.stopped_loop_tombstone() is None
        fresh = _Tombstone(APP)
        _context(tmp_path).seams.register(SEAM, fresh)
        assert seams.stopped_loop_tombstone() is fresh

    def test_the_unload_moves_the_load_before_it_releases(self, registry, monkeypatch, tmp_path):
        """A registration racing the unload lands before the release, or is refused."""
        ctx = _context(tmp_path)
        answers: list[str] = []
        release = seams.release_app

        def _register_then_release(app_id: str) -> None:
            try:
                ctx.seams.register(SEAM, _Tombstone(APP))
                answers.append("registered")
            except PermissionError:
                answers.append("refused")
            release(app_id)

        monkeypatch.setattr(seams, "release_app", _register_then_release)
        module_loader.unload_app_modules(APP)
        assert answers == ["refused"]
        assert seams.stopped_loop_tombstone() is None


class TestAudit:
    def test_each_call_writes_one_row_under_the_apps_own_name(self, registry, tmp_path, audit_rows):
        _context(tmp_path).seams.register(SEAM, _Tombstone(APP))
        with pytest.raises(PermissionError):
            _context(tmp_path, OTHER).seams.register(SEAM, _Tombstone(OTHER))
        with pytest.raises(ValueError):
            _context(tmp_path).seams.register("written by the app", object())
        rows = [r for r in audit_rows if r["operation"].endswith(f".{REGISTER_OPERATION}")]
        assert [(r["operation"], r["outcome"], r["resources"]) for r in rows] == [
            (f"{APP}.{REGISTER_OPERATION}", "granted", SEAM),
            (f"{OTHER}.{REGISTER_OPERATION}", "denied", SEAM),
            (f"{APP}.{REGISTER_OPERATION}", "denied", ""),
        ]
        assert "written by the app" not in repr(audit_rows)

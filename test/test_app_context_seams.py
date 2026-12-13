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
#: The declared seam; :func:`registry` frees it from the wheel copy that holds it.
SEAM = seams.SEAM_AWS_ACCOUNT_POLICY


class _Policy:
    """An ``AwsAccountPolicy`` that names a profile of its own app's."""

    def __init__(self, app_id: str) -> None:
        self.app_id = app_id

    async def resolve_consent_target(self) -> tuple[str, str]:
        return (f"{self.app_id}-profile", "eu-west-1")

    async def configured_region(self, profile: str) -> str:
        return "eu-west-1"

    async def is_sso_profile(self, profile: str) -> bool:
        return False


@pytest.fixture()
def registry(monkeypatch: pytest.MonkeyPatch) -> dict[str, tuple[str, object]]:
    """The real registry after its one-time load, with :data:`SEAM` free of every holder."""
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


def _core_consent_target() -> tuple[str, str]:
    """The (profile, region) core's s3 consent card names (``aws_consent._effective_target``)."""
    from kiro_crew import aws_consent
    from kiro_crew.dashboard.handlers import aws_consent as consent_handlers

    return asyncio.run(consent_handlers._effective_target(aws_consent.SERVICE_S3))


def _default_target() -> tuple[str, str]:
    """What that card names with no provider: the CLI's default chain."""
    from kiro_crew.deploy import profiles as deploy_profiles

    return ("", deploy_profiles.DEFAULT_REGION)


def test_every_context_carries_the_seam(tmp_path):
    for ctx in (AppContext(name=APP, data_dir=tmp_path), _context(tmp_path)):
        assert isinstance(ctx.seams, SeamsSDK)
        assert ctx.sdk_level >= 66


class TestOnlyTheOwnId:
    def test_the_provider_is_held_under_the_contexts_own_id(self, registry, tmp_path):
        provider = _Policy(APP)
        _context(tmp_path).seams.register(SEAM, provider)
        assert seams.aws_account_policy() is provider
        assert registry[SEAM] == (APP, provider)
        assert _core_consent_target() == (f"{APP}-profile", "eu-west-1")

    @pytest.mark.parametrize(
        "call",
        [
            pytest.param(lambda s, p: s.register(SEAM, p, OTHER), id="positional"),
            pytest.param(lambda s, p: s.register(SEAM, p, app_id=OTHER), id="keyword"),
        ],
    )
    def test_no_other_id_can_be_named(self, registry, tmp_path, call):
        with pytest.raises(TypeError):
            call(_context(tmp_path).seams, _Policy(OTHER))
        assert seams.aws_account_policy() is None

    def test_another_apps_release_leaves_the_provider(self, registry, tmp_path):
        provider = _Policy(APP)
        _context(tmp_path).seams.register(SEAM, provider)
        seams.release_app(OTHER)
        module_loader.unload_app_modules(OTHER)
        assert seams.aws_account_policy() is provider


class TestOnlyADeclaredSeam:
    def test_a_seam_whose_provider_needs_a_context_is_declared_and_no_other_is(self):
        assert SEAM in seams.DECLARED_SEAMS
        # Nothing asks it.
        assert seams.SEAM_TRANSFER_STAGING not in seams.DECLARED_SEAMS
        # An adopted tree's hook fills each with no context; declared, either would stay
        # claimable by any in-process app wherever that hook did not run.
        assert seams.SEAM_CREW_RUNTIME not in seams.DECLARED_SEAMS
        assert seams.SEAM_STOPPED_LOOP_TOMBSTONE not in seams.DECLARED_SEAMS

    @pytest.mark.parametrize(
        "name",
        [
            seams.SEAM_CREW_RUNTIME,
            seams.SEAM_STOPPED_LOOP_TOMBSTONE,
            seams.SEAM_TRANSFER_STAGING,
            "no_such_seam",
            "",
            7,
            None,
        ],
    )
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
        first = _Policy(APP)
        _context(tmp_path).seams.register(SEAM, first)
        with pytest.raises(PermissionError, match=f"already provided by app '{APP}'"):
            _context(tmp_path, OTHER).seams.register(SEAM, _Policy(OTHER))
        assert seams.aws_account_policy() is first

    def test_the_same_apps_loader_run_provider_is_never_replaced(self, registry, tmp_path):
        """A provider the app's adopted tree or wheel copy registered keeps the seam."""
        loaded = _Policy(APP)
        # Recorded as the one-time load records what a tree's hook registers.
        registry[SEAM] = seams._builtin_providers[SEAM] = (APP, loaded)
        with pytest.raises(PermissionError, match=f"already provided by app '{APP}'"):
            _context(tmp_path).seams.register(SEAM, _Policy(APP))
        assert seams.aws_account_policy() is loaded
        seams.release_app(APP)
        assert seams.aws_account_policy() is loaded

    @pytest.mark.parametrize("app_id", [APP, OTHER])
    def test_the_private_registry_cannot_replace_a_context_provider(
        self, registry, tmp_path, app_id
    ):
        held = _Policy(APP)
        _context(tmp_path).seams.register(SEAM, held)
        with pytest.raises(ValueError):
            seams.register(SEAM, app_id, _Policy(app_id))
        assert seams.aws_account_policy() is held

    def test_the_same_apps_context_replaces_its_own_provider(self, registry, tmp_path):
        """A retried ``on_startup`` of the same load registers again without failing."""
        _context(tmp_path).seams.register(SEAM, _Policy(APP))
        again = _Policy(APP)
        _context(tmp_path).seams.register(SEAM, again)
        assert seams.aws_account_policy() is again


_HOOKS = """
class _Policy:
    async def resolve_consent_target(self):
        return ("probe-app-profile", "eu-west-1")

    async def configured_region(self, profile):
        return "eu-west-1"

    async def is_sso_profile(self, profile):
        return False


async def on_startup(ctx):
    ctx.seams.register("aws_account_policy", _Policy())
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
            assert _core_consent_target() == (f"{APP}-profile", "eu-west-1")
        finally:
            module_loader.unload_app_modules(APP)
        assert seams.aws_account_policy() is None
        assert _core_consent_target() == _default_target()
        assert SEAM not in registry

    def test_a_context_of_an_unloaded_load_cannot_register(self, registry, tmp_path):
        stale = _context(tmp_path)
        module_loader.unload_app_modules(APP)
        with pytest.raises(PermissionError, match="unloaded since this context was built"):
            stale.seams.register(SEAM, _Policy(APP))
        assert seams.aws_account_policy() is None
        fresh = _Policy(APP)
        _context(tmp_path).seams.register(SEAM, fresh)
        assert seams.aws_account_policy() is fresh

    def test_the_unload_moves_the_load_before_it_releases(self, registry, monkeypatch, tmp_path):
        """A registration racing the unload lands before the release, or is refused."""
        ctx = _context(tmp_path)
        answers: list[str] = []
        release = seams.release_app

        def _register_then_release(app_id: str) -> None:
            try:
                ctx.seams.register(SEAM, _Policy(APP))
                answers.append("registered")
            except PermissionError:
                answers.append("refused")
            release(app_id)

        monkeypatch.setattr(seams, "release_app", _register_then_release)
        module_loader.unload_app_modules(APP)
        assert answers == ["refused"]
        assert seams.aws_account_policy() is None


class TestAudit:
    def test_each_call_writes_one_row_under_the_apps_own_name(self, registry, tmp_path, audit_rows):
        _context(tmp_path).seams.register(SEAM, _Policy(APP))
        with pytest.raises(PermissionError):
            _context(tmp_path, OTHER).seams.register(SEAM, _Policy(OTHER))
        with pytest.raises(ValueError):
            _context(tmp_path).seams.register("written by the app", object())
        rows = [r for r in audit_rows if r["operation"].endswith(f".{REGISTER_OPERATION}")]
        assert [(r["operation"], r["outcome"], r["resources"]) for r in rows] == [
            (f"{APP}.{REGISTER_OPERATION}", "granted", SEAM),
            (f"{OTHER}.{REGISTER_OPERATION}", "denied", SEAM),
            (f"{APP}.{REGISTER_OPERATION}", "denied", ""),
        ]
        assert "written by the app" not in repr(audit_rows)

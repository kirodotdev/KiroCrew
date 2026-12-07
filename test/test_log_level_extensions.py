"""Tests that ``agent.log_level`` governs edition companion and app loggers.

Third-party library loggers must stay at ``WARNING`` while ``kiro_crew``, any
loaded edition companion package, and any loaded installed app package track
``agent.log_level`` both at startup and across runtime updates.
"""

from __future__ import annotations

import dataclasses
import logging
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew import cli
from kiro_crew.apps.module_loader import load_app_module, unload_app_modules
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.handlers.updates import apply_log_level
from kiro_crew.log_packages import reset_managed_log_packages
from kiro_crew.platform.admission import AdmissionDecision
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.discovery import discover_companion_context


@pytest.fixture(autouse=True)
def _restore_logging_state(_floor_monkeypatch):
    root = logging.getLogger()
    kc = logging.getLogger("kiro_crew")
    saved_root = (root.handlers[:], root.level)
    saved_kc = (kc.handlers[:], kc.level)
    root.handlers[:] = []
    kc.handlers[:] = []
    _floor_monkeypatch.setattr("kiro_crew.cli._fd_is_regular_file", lambda _fd: False)
    _floor_monkeypatch.setattr("kiro_crew.cli._fd_targets_file", lambda _fd, _p: False)
    yield
    cli._stop_log_queue_listener()
    reset_managed_log_packages()
    for lgr, (handlers, lvl) in ((root, saved_root), (kc, saved_kc)):
        for h in lgr.handlers[:]:
            if h not in handlers:
                lgr.removeHandler(h)
                h.close()
        lgr.handlers[:] = handlers
        lgr.setLevel(lvl)


def test_edition_package_tracks_startup_and_runtime_log_levels(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(lambda: KiroCrewConfig()))

    # Start at INFO via -v before companion discovery runs (matching real CLI boot).
    cli._setup_cli_logging("status", 1)
    assert logging.getLogger().level == logging.WARNING

    class FakeIdentity:
        pass

    FakeIdentity.__module__ = "my_edition_auth.identity"

    def build_context(cfg):
        return dataclasses.replace(
            build_default_context(cfg),
            identity=FakeIdentity(),  # type: ignore[arg-type]
        )

    build_context.__module__ = "my_edition.plugin"

    ep = MagicMock()
    ep.name = "my-edition"
    ep.module = "my_edition.plugin"
    ep.value = "my_edition.plugin:build_context"
    ep.load.return_value = build_context

    monkeypatch.setattr(
        "kiro_crew.platform.discovery.evaluate_admission",
        lambda _ep, _policy: AdmissionDecision(allowed=True, reason="ok", manifest=None),
    )

    policy = MagicMock()
    discover_companion_context(
        "enterprise",
        KiroCrewConfig(),
        policy=policy,
        entry_points=[ep],
    )

    edition_logger = logging.getLogger("my_edition.sign_in")
    adapter_logger = logging.getLogger("my_edition_auth.identity")
    third_party_logger = logging.getLogger("unrelated_third_party.client")

    assert edition_logger.getEffectiveLevel() == logging.INFO
    assert adapter_logger.getEffectiveLevel() == logging.INFO
    assert third_party_logger.getEffectiveLevel() == logging.WARNING

    assert apply_log_level("DEBUG", source="dashboard")
    assert edition_logger.getEffectiveLevel() == logging.DEBUG
    assert adapter_logger.getEffectiveLevel() == logging.DEBUG
    assert logging.getLogger("kiro_crew.gateway").getEffectiveLevel() == logging.DEBUG
    assert third_party_logger.getEffectiveLevel() == logging.WARNING

    assert apply_log_level("WARNING", source="config")
    assert edition_logger.getEffectiveLevel() == logging.WARNING
    assert adapter_logger.getEffectiveLevel() == logging.WARNING


def test_installed_app_packages_track_log_level_and_reset_on_unload(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(lambda: KiroCrewConfig()))
    monkeypatch.setattr("kiro_crew.apps.module_loader.app_execution_denied", lambda *_a, **_k: "")

    cli._setup_cli_logging("status", 1)

    app_dir = Path(tmp_path) / "apps" / "sample_app"
    real_pkg_dir = app_dir / "sample_app_pkg"
    real_pkg_dir.mkdir(parents=True)
    helper_file = real_pkg_dir / "helper.py"
    helper_file.write_text("VALUE = 1\n", encoding="utf-8")

    hook_file = app_dir / "hooks.py"
    hook_file.write_text(
        "\n".join(
            [
                "import importlib.util, logging, sys",
                "from pathlib import Path",
                "pkg_dir = Path(__file__).resolve().parent / 'sample_app_pkg'",
                "spec = importlib.util.spec_from_file_location(",
                "    'sample_app_pkg.helper', str(pkg_dir / 'helper.py')",
                ")",
                "mod = importlib.util.module_from_spec(spec)",
                "sys.modules['sample_app_pkg.helper'] = mod",
                "spec.loader.exec_module(mod)",
                "pkg = type(sys)('sample_app_pkg')",
                "pkg.__path__ = [str(pkg_dir)]",
                "sys.modules['sample_app_pkg'] = pkg",
                "def on_start():",
                "    return logging.getLogger(__name__).getEffectiveLevel()",
            ]
        ),
        encoding="utf-8",
    )

    app_name = "sample_app"
    # The hook binds these names itself; registering them first lets monkeypatch
    # drop whatever unload leaves behind on teardown.
    monkeypatch.setitem(sys.modules, "sample_app_pkg", None)
    monkeypatch.setitem(sys.modules, "sample_app_pkg.helper", None)
    try:
        fn = load_app_module(app_name, app_dir, "hooks:on_start")
        assert fn() == logging.INFO
        assert logging.getLogger("sample_app_pkg.helper").getEffectiveLevel() == logging.INFO
        assert logging.getLogger("unrelated_third_party.sdk").getEffectiveLevel() == logging.WARNING

        assert apply_log_level("DEBUG", source="dashboard")
        assert fn() == logging.DEBUG
        assert logging.getLogger("sample_app_pkg.helper").getEffectiveLevel() == logging.DEBUG
    finally:
        unload_app_modules(app_name)

    assert logging.getLogger("sample_app_pkg.helper").getEffectiveLevel() == logging.WARNING
